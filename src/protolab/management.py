"""Local lifecycle and archive operations shared by the management interfaces."""
import json
from itertools import islice
from pathlib import Path
import subprocess
import sys
import threading
import time
import os
import tempfile

from . import trace
from .configuration import load_config
from .discovery import StartupError, entries


def protocols() -> dict:
    """List installed protocol IDs and their providing distributions."""
    rows = [dict(id=e.name, package=e.dist.name, version=e.dist.version) for e in entries()]
    duplicate = len({r["id"] for r in rows}) != len(rows)
    return {"protocols": rows, "error": "duplicate_protocol_id" if duplicate else None}


def trace_verify(path: str) -> dict:
    """Verify a local pcapng archive and report completeness."""
    return trace.inspect(Path(path))


def trace_inspect(path: str, packet: int | None = None, after: int = 0,
                  offset: int = 0, limit: int = 100) -> dict:
    """Read archive records. Continue with nextOffset and the same filters."""
    if offset < 0 or after < 0 or not 1 <= limit <= 512:
        raise ValueError("invalid archive pagination")
    stream = trace.records(Path(path), packet=packet, after=after)
    try:
        rows = list(islice(stream, offset, offset + limit + 1))
    finally:
        stream.close()
    return {"records": rows[:limit], "nextOffset": offset + limit if len(rows) > limit else None}


def trace_recover(path: str, output: str) -> dict:
    """Recover complete blocks into a new local output file."""
    return trace.recover(Path(path), Path(output))


class Session:
    """Own at most one child and reap it when the management session closes."""
    def __init__(self):
        self.process = None
        self.instance = None
        self.lock = threading.Lock()

    def start_run(self, config: str) -> dict:
        """Start a mock using a local run.toml. Returns the instance descriptor path."""
        with self.lock:
            if self.process and self.process.poll() is None:
                raise StartupError("instance_active", "stop the running instance first")
            config_path = Path(config).resolve()
            settings, _, _ = load_config(config_path)
            ready = config_path.parent / settings["ready"]
            with tempfile.TemporaryDirectory() as directory:
                return self._launch(config_path, ready, Path(directory) / "diagnostic.json")

    def _launch(self, config_path, ready, report):
        self.instance = None
        self.process = subprocess.Popen(
            [sys.executable, "-m", "protolab.cli", "serve", "--config", str(config_path)],
            env={**os.environ, "_PROTOLAB_STARTUP_REPORT": str(report)},
            stdin=subprocess.DEVNULL, stdout=sys.stderr)
        try:
            deadline = time.monotonic() + 20
            while self.process.poll() is None:
                if ready.exists():
                    info = json.loads(ready.read_text())
                    if info["pid"] != self.process.pid:
                        raise ValueError("instance descriptor belongs to another process")
                    self.instance = info
                    return {"run": info["run"], "endpoint": info["endpoint"], "instance": str(ready)}
                if time.monotonic() >= deadline:
                    raise TimeoutError("mock startup timed out")
                time.sleep(.05)
            if report.exists():
                raise StartupError(*json.loads(report.read_text(encoding="utf-8")))
            raise StartupError("startup_failed", f"mock exited with status {self.process.returncode}")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process and self.process.poll() is None:
            from .client import open_control
            try:
                if self.instance:
                    with open_control(self.instance, "stop", method="POST", timeout=2):
                        pass
                else:
                    self.process.terminate()
            except OSError:
                pass
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
