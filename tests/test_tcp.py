import json
from pathlib import Path
import socket
import tempfile
import unittest

from protolab.client import open_control
from protolab.management import Session
from protolab.trace import inspect, records


class TcpEcho(unittest.TestCase):
    def test_stream_and_shutdown(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = root / "run.toml"
        config.write_text('[run]\nprotocol="echo"\ntransport="tcp"\nready="instance"\ntrace="archive"')
        session = Session()
        self.addCleanup(session.close)
        endpoint = tuple(session.start_run(str(config))["endpoint"])
        with open_control(session.instance, "run") as response:
            self.assertEqual(json.load(response)["observation"], "application_tcp")
        payload = bytes(range(256)) * 512
        with socket.create_connection(endpoint, timeout=5) as first, socket.create_connection(endpoint, timeout=5) as second:
            first.sendall(payload[:7])
            first.sendall(payload[7:])
            first.shutdown(socket.SHUT_WR)
            with first.makefile("rb") as stream:
                self.assertEqual(stream.read(), payload)
            second.sendall(b"second")
            with second.makefile("rb") as stream:
                self.assertEqual(stream.read(6), b"second")
                session.close()
                self.assertEqual(stream.read(), b"")
        self.assertTrue(inspect(root / "archive")["complete"])
        self.assertTrue(any(row.get("observation") == "application_tcp" for row in records(root / "archive")))

    def test_datagram_plugin_requires_explicit_stream_support(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = root / "run.toml"
        config.write_text('[run]\nprotocol="contract-probe"\ntransport="tcp"\nready="instance"\n'
                          'trace="archive"\n[plugin]\nprefix="probe"')
        session = Session()
        self.addCleanup(session.close)
        with self.assertRaisesRegex(ValueError, "unsupported_transport"):
            session.start_run(str(config))
        self.assertFalse((root / "instance").exists())
