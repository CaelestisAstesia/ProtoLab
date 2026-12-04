"""MCP stdio adapter for managed and externally started instances."""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.error import HTTPError

from .client import open_control, request_path
from .management import Session, protocols, trace_inspect, trace_recover, trace_verify


def serve_stdio(path):
    try:
        from mcp.server.fastmcp import FastMCP
    except ModuleNotFoundError as error:
        if error.name == "mcp":
            raise ValueError("install the ProtoLab mcp extra to use this command") from error
        raise
    session = Session()
    bound = json.loads(path.read_text()) if path else None

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            session.close()

    server = FastMCP("ProtoLab", lifespan=lifespan)
    if path is None:
        for tool in (protocols, trace_verify, trace_inspect, trace_recover):
            server.tool()(tool)

        @server.tool()
        def start_run(config: str) -> dict:
            """Start and select a local mock from an absolute run.toml path."""
            nonlocal bound
            result = session.start_run(config)
            bound = None
            return result

        @server.tool()
        def attach_run(instance_path: str) -> dict:
            """Connect to a running instance via its private descriptor. Leave it running on disconnect."""
            nonlocal bound
            if session.process and session.process.poll() is None:
                raise ValueError("stop the managed run before attaching another")
            info = json.loads(Path(instance_path).read_text())
            with open_control(info, "run") as response:
                status = json.load(response)
            if status["run"] != info["run"]:
                raise ValueError("stale instance descriptor")
            bound = info
            return status

    def current():
        instance = session.instance if session.process and session.process.poll() is None else bound
        if not instance:
            raise ValueError("start a run first")
        return instance

    def call(route, body=None, *, post=False, timeout=8):
        data = None if body is None else json.dumps(body, allow_nan=False).encode()
        try:
            with open_control(current(), route, method="POST" if post else "GET", body=data, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as error:
            with error:
                detail = json.load(error).get("detail", "request failed")
            raise ValueError(f"HTTP {error.code}: {detail}") from None

    @server.tool()
    def status() -> dict:
        """Read run identity, protocol endpoint, health and trace budget."""
        return call("run")

    @server.tool()
    def capabilities() -> dict:
        """Discover the selected protocol plugin's actions and argument schemas."""
        return call("capabilities")

    @server.tool()
    def invoke(request_id: str, action: str, arguments: dict) -> dict:
        """Invoke a discovered action. Reuse the same ID and arguments for retries."""
        return call("requests", {"id": request_id, "runId": current()["run"],
                                 "action": action, "arguments": arguments}, post=True)

    @server.tool()
    def request_result(request_id: str) -> dict:
        """Look up a previously submitted action in this run."""
        return call(request_path(request_id))

    def read_events(after, limit, wait_seconds):
        if after < 0 or not 1 <= limit <= 128:
            raise ValueError("expected after >= 0 and limit in 1..128")
        if not 0 <= wait_seconds <= 20:
            raise ValueError("expected wait_seconds in 0..20")
        deadline = time.monotonic() + wait_seconds
        batch = call(f"events?after={after}&limit={limit}&wait_seconds={wait_seconds}", timeout=wait_seconds + 8)
        if "nextCursor" in batch:
            return batch
        # Older hosts ignore pagination and waiting parameters.
        while not batch["events"] and time.monotonic() < deadline:
            time.sleep(min(.2, max(0, deadline - time.monotonic())))
            batch = call(f"events?after={after}")
        rows = batch["events"][:limit]
        return {"run": batch["run"], "events": rows, "earliest": batch["earliest"],
                "gap": bool(batch["earliest"] and after + 1 < batch["earliest"]),
                "nextCursor": rows[-1]["sequence"] if rows else after,
                "hasMore": len(batch["events"]) > limit}

    @server.tool()
    async def events(after: int = 0, limit: int = 50, wait_seconds: float = 0) -> dict:
        """Read recent events after a sequence. Continue with nextCursor; gap flags lost live history."""
        return await asyncio.to_thread(read_events, after, limit, wait_seconds)

    @server.tool()
    def packet(number: int) -> dict:
        """Read raw hex bytes of one recently observed packet by its packet number."""
        if number < 1:
            raise ValueError("expected a positive packet number")
        return call(f"packets/{number}")

    @server.tool()
    def mark(label: str) -> dict:
        """Append one operator label to the trace. Each call creates a new event."""
        return call("marks", {"label": label}, post=True)

    @server.tool()
    def stop() -> dict:
        """Explicitly stop the bound ProtoLab run and initiate trace sealing."""
        owned = session.process if not bound else None
        result = call("stop", post=True)
        if owned:
            code = owned.wait(timeout=15)
            if code:
                raise ValueError(f"mock shutdown failed (exit {code})")
            result["state"] = "stopped"
        return result

    server.run(transport="stdio")
