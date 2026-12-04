"""Public smoke test of the installed package using a synthetic loopback datagram."""
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from protolab.client import open_control


class EchoTest(unittest.IsolatedAsyncioTestCase):
    async def test_control_and_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "run.toml"
            config.write_text('[run]\nprotocol="echo"\nready="instance.json"\ntrace="echo.pcapng"\n')
            command = StdioServerParameters(command=sys.executable, args=["-m", "protolab.cli", "mcp"])
            async with stdio_client(command) as pipes, ClientSession(*pipes) as client:
                await client.initialize()

                async def call(tool, **args):
                    response = await client.call_tool(tool, args)
                    self.assertFalse(response.isError, response.content)
                    return json.loads(response.content[0].text)

                installed = await call("protocols")
                self.assertIn("echo", [entry["id"] for entry in installed["protocols"]])
                run = await call("start_run", config=str(config))
                instance = json.loads(Path(run["instance"]).read_text())
                with open_control(instance, "run") as response:
                    self.assertEqual(json.load(response)["run"], run["run"])
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
                    peer.settimeout(3)
                    peer.sendto(b"hello", tuple(run["endpoint"]))
                    self.assertEqual(peer.recv(128), b"hello")
                await call("stop")
                self.assertTrue((await call("trace_verify", path=str(root / "echo.pcapng")))["complete"])
