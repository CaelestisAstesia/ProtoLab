"""Loopback HTTP management endpoint independent of a running mock."""
from contextlib import asynccontextmanager
import hmac
import json
import os
import secrets
import socket

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
import uvicorn

from .discovery import StartupError
from .management import Session, protocols, trace_inspect, trace_recover, trace_verify
from .privatefile import private_file


def serve_management(ready):
    session = Session()
    token = secrets.token_urlsafe(32)

    def authorize(authorization: str = Header(default="")):
        if not hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            raise HTTPException(403, "access_denied")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        @asynccontextmanager
        async def lifespan(app):
            with private_file(ready) as descriptor:
                identity = os.fstat(descriptor.fileno())
                descriptor.write(json.dumps(dict(controlPort=listener.getsockname()[1], token=token)).encode())
            try:
                yield
            finally:
                session.close()
                if ready.exists() and os.path.samestat(identity, ready.stat()):
                    ready.unlink()

        app = FastAPI(lifespan=lifespan, dependencies=[Depends(authorize)])

        async def invalid(request, error):
            if isinstance(error, StartupError):
                return JSONResponse({"code": error.code, "detail": error.detail}, status_code=400)
            return JSONResponse({"detail": str(error)}, status_code=400)

        for error in (ValueError, OSError, KeyError):
            app.add_exception_handler(error, invalid)
        app.get("/v1/protocols")(protocols)
        app.post("/v1/runs")(session.start_run)
        app.get("/v1/trace/verify")(trace_verify)
        app.get("/v1/trace/inspect")(trace_inspect)
        app.post("/v1/trace/recover")(trace_recover)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        server.run(sockets=[listener])
        if not server.started:
            raise RuntimeError("management API startup failed")
