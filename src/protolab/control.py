"""Authenticated loopback control interface. Protocol actions belong to the plugin."""
import asyncio
from contextlib import asynccontextmanager, closing
import hashlib
import hmac
import sqlite3
import json
import socket
from itertools import islice

from fastapi import FastAPI, Header, HTTPException, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ConfigDict
import uvicorn

from .discovery import StartupError
from .sdk import DatagramSendError, current_request


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=256)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    action: str = Field(min_length=1, max_length=128)
    arguments: dict = Field(default_factory=dict)
    runId: str | None = None


def serve(run):
    control = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with control, closing(sqlite3.connect("", isolation_level=None)) as ledger:
        control.bind(("127.0.0.1", 0))
        control.listen()
        port = control.getsockname()[1]

        startup_error = None

        @asynccontextmanager
        async def lifespan(app):
            nonlocal startup_error
            try:
                await run.start(port)
            except StartupError as error:
                startup_error = error
            except FileExistsError:
                startup_error = StartupError("output_exists", "choose fresh run.ready and run.trace paths")
            except OSError:
                startup_error = StartupError("startup_io_failed", "check output permissions and run.port")
            except Exception:
                startup_error = StartupError("startup_failed", "check plugin startup and archive configuration")
            if startup_error:
                raise startup_error
            try:
                yield
            finally:
                await run.stop()

        async def authorize(authorization: str = Header(default="")):
            if not hmac.compare_digest(authorization.encode(), ("Bearer " + run.token).encode()):
                raise HTTPException(403, "access_denied")

        app = FastAPI(lifespan=lifespan, dependencies=[Depends(authorize)], docs_url=None, redoc_url=None)
        ledger.execute("CREATE TABLE requests(id TEXT PRIMARY KEY, fingerprint TEXT, result TEXT)")
        def saved(identity):
            return ledger.execute("SELECT fingerprint, result FROM requests WHERE id=?", (identity,)).fetchone()
        command_lock = asyncio.Lock()

        @app.get("/v1/run")
        async def status():
            return {"run": run.id, "endpoint": run.local, "failure": run.failure, **run.identity,
                    "phase": "stopping" if run.server.should_exit else "running",
                    "lastSequence": run.events[-1]["sequence"] if run.events else 0,
                    "traceBudget": run.trace_budget, "budgetWarning": run.budget_warning}

        @app.post("/v1/marks")
        async def mark(note: Mark):
            if run.closing or run.server.should_exit:
                raise HTTPException(409, "run_stopping")
            return await run.write(run.trace.event, "mark", label=note.label)

        @app.get("/v1/packets/{number}")
        async def packet(number: int):
            data = run.recent_packets.get(number)
            if data is None:
                raise HTTPException(410 if 0 < number <= run.trace.packets else 404, "packet_unavailable")
            return {"run": run.id, "packet": number, "payload": data.hex()}

        @app.get("/v1/capabilities")
        async def capabilities():
            return run.plugin.capabilities

        @app.get("/v1/events")
        async def events(after: int = 0, follow: bool = False,
                         limit: int = Query(1024, ge=1, le=1024),
                         wait_seconds: float = Query(0, ge=0, le=20, allow_inf_nan=False)):
            if follow:
                async def stream():
                    cursor = after
                    while not run.server.should_exit:
                        batch = [item for item in run.events if item["sequence"] > cursor]
                        if batch and batch[0]["sequence"] > cursor + 1:
                            yield json.dumps({"gapBefore": batch[0]["sequence"]}) + "\n"
                        for item in batch:
                            yield json.dumps(item) + "\n"
                            cursor = item["sequence"]
                        if not batch:
                            yield json.dumps({"cursor": cursor}) + "\n"
                        await asyncio.sleep(1)
                return StreamingResponse(stream(), media_type="application/x-ndjson")
            deadline = asyncio.get_running_loop().time() + wait_seconds
            while not run.server.should_exit and (not run.events or run.events[-1]["sequence"] <= after):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                run.events_changed.clear()
                try:
                    await asyncio.wait_for(run.events_changed.wait(), remaining)
                except TimeoutError:
                    break
            earliest = run.events[0]["sequence"] if run.events else None
            batch = list(islice((e for e in run.events if e["sequence"] > after), limit + 1))
            rows = batch[:limit]
            return {"run": run.id, "earliest": earliest, "events": rows,
                    "gap": earliest is not None and after + 1 < earliest,
                    "nextCursor": rows[-1]["sequence"] if rows else after,
                    "hasMore": len(batch) > limit}

        @app.get("/v1/requests")
        @app.get("/v1/requests/{identity}")
        async def lookup(identity: str):
            row = saved(identity)
            if row is None:
                raise HTTPException(404, "unknown_request")
            return json.loads(row[1])

        @app.post("/v1/requests")
        async def invoke(command: Command):
            if command.runId is not None and command.runId != run.id:
                raise HTTPException(409, "stale_run")
            data = command.model_dump()
            signature = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
            async with command_lock:
                row = saved(command.id)
                if row:
                    prior, result = row
                    if signature != prior:
                        raise HTTPException(409, "request_id_conflict")
                    return json.loads(result)
                if command.action not in run.plugin.capabilities:
                    raise HTTPException(422, "unknown_action")
                await run.write(run.trace.event, "command", request=command.id, action=command.action,
                                fingerprint=signature)
                result = {"id": command.id, "state": "unknown"}
                ledger.execute("INSERT INTO requests VALUES(?,?,?)", (command.id, signature, json.dumps(result)))
                token = current_request.set(command.id)
                try:
                    async with asyncio.timeout(5):
                        value = await run.plugin.invoke(command.action, command.arguments)
                    result.update(state="completed", value=value)
                except DatagramSendError:
                    result.update(state="failed", error="local_send_failed")
                except ValueError:
                    result.update(state="rejected")
                except TimeoutError:
                    result.update(state="unknown", error="action_timeout")
                except Exception:
                    run.fail("plugin_control_failed")
                    raise
                finally:
                    current_request.reset(token)
                ledger.execute("UPDATE requests SET result=? WHERE id=?", (json.dumps(result), command.id))
                await run.write(run.trace.event, "command_result", request=command.id, state=result["state"])
                return result

        @app.post("/v1/stop")
        async def stop():
            run.server.should_exit = True
            run.events_changed.set()
            return {"run": run.id, "state": "stopping"}

        run.server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error",
                                                   lifespan="on", timeout_graceful_shutdown=8))
        try:
            run.server.run(sockets=[control])
        except KeyboardInterrupt:
            if not run.server.started:
                raise
        if startup_error:
            raise startup_error
        if run.failure or not run.server.started:
            raise RuntimeError(run.failure or "startup_failed")
