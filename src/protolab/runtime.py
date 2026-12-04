"""Local UDP service. The plugin owns protocol decisions."""
import asyncio
from collections import OrderedDict, deque
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import secrets
import socket
import uuid

from .discovery import StartupError
from .sdk import Datagram, DatagramSendError, Services, current_request
from .trace import Trace, private_file


class Run:
    def __init__(self, plugin, trace, ready, port, trace_budget=None, identity=None, host="127.0.0.1"):
        if trace_budget is not None and (type(trace_budget) is not int or trace_budget < 1024):
            raise ValueError("trace_budget must be at least 1024 bytes")
        self.identity = identity or {}
        self.trace_budget = trace_budget
        self.budget_warning = False
        self.recent_packets = OrderedDict()
        self.plugin = plugin
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            raise ValueError("port must be in 0..65535")
        if Path(ready).resolve() in (Path(trace).resolve(), Path(str(trace) + ".partial").resolve()):
            raise ValueError("ready and trace must use distinct paths")
        self.trace_path = trace
        self.ready = Path(ready)
        if not isinstance(host, str) or not IPv4Address(host).is_loopback:
            raise ValueError("host must be a loopback IPv4 address")
        self.host = host
        self.port = port
        self.id = str(uuid.uuid4())
        self.token = secrets.token_urlsafe(32)
        self.events = deque(maxlen=1024)
        self.events_changed = asyncio.Event()
        self.write_lock = asyncio.Lock()
        self.pending = set()
        self.by_peer = {}
        self.failure = None
        self.server = None
        self.ingesting = None
        self.tasks = set()
        self.sends = set()
        self.peers = set()
        self.closing = False

    @staticmethod
    async def writer_call(method, *args, **kwargs):
        worker = asyncio.create_task(asyncio.to_thread(method, *args, **kwargs))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise

    async def write(self, method, *args, **kwargs):
        async with self.write_lock:
            try:
                record = await self.writer_call(method, *args, **kwargs)
            except Exception:
                self.fail("trace_write_failed")
                raise
            if record["kind"] == "packet":
                self.recent_packets[record["packet"]] = args[1]
                if len(self.recent_packets) > 128:
                    self.recent_packets.popitem(last=False)
            self.events.append({k: v for k, v in record.items() if k != "payload"})
            if self.trace_budget is not None:
                size = self.trace.stream.tell()
                self.budget_warning = size * 10 >= self.trace_budget * 8
                if size >= self.trace_budget and self.failure is None:
                    self.fail("trace_budget_exhausted")
                    self.events.append(await self.writer_call(self.trace.event, "trace_budget_exhausted",
                                                              size=size, budget=self.trace_budget))
            self.events_changed.set()
            return record

    def fail(self, reason):
        self.events_changed.set()
        self.failure = self.failure or reason
        self.server.should_exit = True

    async def start(self, control_port):
        self.trace = Trace(self.trace_path, self.id)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            await self.write(self.trace.event, "runtime", **self.identity)
            try:
                self.sock.bind((self.host, self.port))
            except OSError:
                raise StartupError("bind_failed", "check run.host and choose an available run.port") from None
            self.sock.setblocking(False)
            self.local = self.sock.getsockname()
            if hasattr(self.plugin, "start"):
                try:
                    await self.plugin.start(Services(self.emit, self.send, self.spawn))
                except Exception:
                    raise StartupError("plugin_start_failed", "check plugin startup and [plugin] configuration") from None
            initial = dict(run=self.id, token=self.token, controlPort=control_port,
                           endpoint=self.local, pid=os.getpid())
            temporary = self.ready.with_name(self.ready.name + "." + self.id)
            with private_file(temporary) as out:
                out.write(json.dumps(initial).encode())
            try:
                self.ready_identity = temporary.stat()
                os.link(temporary, self.ready)
            finally:
                temporary.unlink(missing_ok=True)
            self.receiver = asyncio.create_task(self.receive())
        except BaseException:
            self.closing = True
            try:
                await self.close_plugin()
            finally:
                self.sock.close()
                self.trace.close(False)
            raise

    async def receive(self):
        loop = asyncio.get_running_loop()
        try:
            while not self.failure:
                data, peer = await loop.sock_recvfrom(self.sock, 65535)
                self.ingesting = asyncio.create_task(self.admit(data, peer))
                await asyncio.shield(self.ingesting)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.fail("receive_failed")

    async def admit(self, data, peer):
        rec = await self.write(self.trace.packet, "receive", data, peer, self.local)
        if len(self.pending) >= 256 or (peer not in self.peers and len(self.peers) >= 65536):
            self.fail("capacity_exceeded")
            return
        self.peers.add(peer)
        packet = Datagram(rec["packet"], data, peer, self.local)
        task = asyncio.create_task(self.handle(packet, self.by_peer.get(peer)))
        self.pending.add(task)
        self.by_peer[peer] = task
        task.add_done_callback(self.pending.discard)

    async def emit(self, name, fields):
        return await self.write(self.trace.event, "protocol", name=name, fields=fields, request=current_request.get())

    def spawn(self, coroutine):
        if self.closing:
            coroutine.close()
            raise RuntimeError("run stopping")
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        def completed(done):
            self.tasks.discard(done)
            if not done.cancelled() and done.exception() is not None:
                self.fail("plugin_task_failed")
        task.add_done_callback(completed)
        return task

    async def cancel_tasks(self):
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close_plugin(self):
        try:
            async with asyncio.timeout(5):
                await self.cancel_tasks()
                await self.plugin.close()
        except Exception:
            self.fail("plugin_close_failed")
        finally:
            try:
                async with asyncio.timeout(5):
                    await asyncio.gather(*tuple(self.sends), return_exceptions=True)
            except TimeoutError:
                self.fail("pending_send_unknown")

    async def send(self, peer, payload, comment, related=None):
        task = asyncio.create_task(self.submit(peer, payload, comment, related))
        self.sends.add(task)
        def finished(done):
            self.sends.discard(done)
            if done.cancelled():
                self.fail("pending_send_unknown")
            else:
                done.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def submit(self, peer, payload, comment, related):
        if peer not in self.peers or not isinstance(payload, bytes) or len(payload) > 65507:
            raise ValueError("invalid datagram or unobserved peer")
        attempt = await self.write(self.trace.event, "send_attempt", related=related,
                                   payload=payload.hex(), comment=comment, request=current_request.get())
        try:
            await asyncio.get_running_loop().sock_sendto(self.sock, payload, peer)
        except OSError as error:
            await self.write(self.trace.event, "send_error", attempt=attempt["sequence"],
                             errno=error.errno)
            raise DatagramSendError(error.errno, "local datagram submission failed") from error
        return await self.write(self.trace.packet, "send", payload, peer, self.local, comment,
                                attempt["sequence"])

    async def handle(self, packet, previous):
        try:
            if previous:
                await asyncio.shield(previous)
            decision = await self.plugin.receive(packet)
            await self.write(self.trace.event, "annotation", packet=packet.packet_id,
                             comment=decision.comment)
            if decision.reply is not None:
                await self.send(packet.peer, decision.reply, decision.reply_comment, packet.packet_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.fail("packet_handling_failed")
        finally:
            if self.by_peer.get(packet.peer) is asyncio.current_task():
                del self.by_peer[packet.peer]

    async def stop(self):
        self.closing = True
        self.receiver.cancel()
        await asyncio.gather(self.receiver, return_exceptions=True)
        if self.ingesting is not None:
            await asyncio.gather(self.ingesting, return_exceptions=True)
        try:
            async with asyncio.timeout(5):
                await asyncio.gather(*tuple(self.pending))
        except TimeoutError:
            self.fail("shutdown_timeout")
        finally:
            try:
                await self.close_plugin()
            finally:
                self.sock.close()
                try:
                    if self.ready.exists() and os.path.samestat(self.ready_identity, self.ready.stat()):
                        self.ready.unlink()
                except OSError:
                    self.fail("ready_cleanup_failed")
                finally:
                    async with self.write_lock:
                        try:
                            await asyncio.to_thread(self.trace.close, self.failure is None)
                        except Exception:
                            self.fail("trace_seal_failed")
                            raise
