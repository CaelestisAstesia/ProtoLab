import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from protolab.client import open_control
from protolab.management import Session, trace_verify


@asynccontextmanager
async def bridge():
    params = StdioServerParameters(command=sys.executable, args=["-m", "protolab.cli", "mcp"])
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        yield client


async def tool(client, name, **arguments):
    result = await client.call_tool(name, arguments)
    if result.isError:
        raise AssertionError(result.content)
    return json.loads(result.content[0].text)


class HostContract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = root / "run.toml"
        self.config.write_text('[run]\nprotocol="contract-probe"\nready="ready"\ntrace="trace"\n'
                               '[plugin]\nprefix="reply:"\n')
        self.ready = root / "ready"
        self.trace = root / "trace"

    async def test_external_wheel_and_owned_disconnect(self):
        async with bridge() as client:
            plugins = (await tool(client, "protocols"))["protocols"]
            self.assertIn({"id": "contract-probe", "package": "protolab-contract-probe",
                           "version": "1.0.0"}, plugins)
            started = await tool(client, "start_run", config=str(self.config))
            self.assertIn("count", await tool(client, "capabilities"))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
                peer.settimeout(3)
                peer.sendto(b"ping", tuple(started["endpoint"]))
                self.assertEqual(peer.recv(64), b"reply:ping")
            result = await tool(client, "invoke", request_id="first", action="count", arguments={})
            self.assertEqual(result["value"], {"count": 1})
        self.assertFalse(self.ready.exists())
        self.assertTrue(trace_verify(str(self.trace))["complete"])

    async def test_attached_disconnect_and_events(self):
        owner = Session()
        self.addCleanup(owner.close)
        owner.start_run(str(self.config))
        async with bridge() as client:
            await tool(client, "attach_run", instance_path=str(self.ready))
            page = await tool(client, "events", limit=1)
            self.assertEqual(len(page["events"]), 1)
            self.assertTrue(page["hasMore"])
            status = await tool(client, "status")
            def wait_page():
                path = f"events?after={status['lastSequence']}&limit=1&wait_seconds=3"
                with open_control(owner.instance, path) as resp:
                    return json.load(resp)
            waiting = asyncio.create_task(asyncio.to_thread(wait_page))
            await asyncio.sleep(.1)
            mark = await tool(client, "mark", label="test")
            self.assertEqual((await waiting)["events"], [mark])
            empty = await tool(client, "events", after=mark["sequence"], wait_seconds=.05)
            self.assertEqual(empty["events"], [])
        with open_control(owner.instance, "run") as response:
            self.assertEqual(json.load(response)["phase"], "running")

    async def test_retry_and_existing_archive(self):
        valid = self.config.read_text()
        self.config.write_text(valid.replace('prefix="reply:"', 'secret="hidden-test-value"'))
        async with bridge() as client:
            result = await client.call_tool("start_run", {"config": str(self.config)})
            self.assertTrue(result.isError)
            self.assertIn("plugin_init_failed", result.content[0].text)
            self.assertNotIn("hidden-test-value", result.content[0].text)
            self.config.write_text(valid)
            self.trace.write_bytes(b"preserve")
            result = await client.call_tool("start_run", {"config": str(self.config)})
            self.assertTrue(result.isError)
            self.assertIn("output_exists", result.content[0].text)
            self.assertEqual(self.trace.read_bytes(), b"preserve")
            self.config.write_text(valid.replace('trace="trace"', 'trace="fresh"'))
            await tool(client, "start_run", config=str(self.config))
            await tool(client, "stop")

    def test_http_and_cli_validation(self):
        self.config.write_text('[run]\nport=42\n')
        cli = [sys.executable, "-m", "protolab.cli"]
        result = subprocess.run([*cli, "serve", "--config", self.config], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid_config: run.protocol", result.stderr)
        manager = self.ready.with_name("manager")
        process = subprocess.Popen([*cli, "api", "--ready", manager])
        try:
            deadline = time.monotonic() + 10
            while not manager.exists() or not manager.stat().st_size:
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.05)
            with self.assertRaises(HTTPError) as failure:
                open_control(json.loads(manager.read_text()), "runs?" + urlencode({"config": self.config}),
                             method="POST")
            with failure.exception as response:
                error = json.load(response)
            self.assertEqual(error["code"], "invalid_config")
            self.assertIn("run.protocol", error["detail"])
        finally:
            process.terminate()
            process.wait(10)

    def test_duplicate_providers(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from protolab.discovery import StartupError, selected

        providers = [SimpleNamespace(name="probe", dist=SimpleNamespace(name=name, version="1.1"))
                     for name in ("first", "second")]
        with patch("protolab.discovery.entries", return_value=providers):
            with self.assertRaises(StartupError) as failure:
                selected("probe")
        self.assertEqual(failure.exception.code, "duplicate_protocol_id")
        for dist in ("first 1.1", "second 1.1"):
            self.assertIn(dist, failure.exception.detail)

    @unittest.skipUnless(sys.platform == "win32", "Windows DACL")
    def test_descriptor_acl(self):
        import win32api
        import win32con
        import win32security

        owner = Session()
        self.addCleanup(owner.close)
        owner.start_run(str(self.config))
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        finally:
            token.Close()
        sd = win32security.GetFileSecurity(str(self.ready), win32security.DACL_SECURITY_INFORMATION)
        acl = sd.GetSecurityDescriptorDacl()
        trustees = {win32security.ConvertSidToStringSid(acl.GetAce(i)[2]) for i in range(acl.GetAceCount())}
        self.assertEqual(trustees, {"S-1-5-18", win32security.ConvertSidToStringSid(user)})
