"""Host configuration and safe startup diagnostics shared by all front ends."""
import ipaddress
from pathlib import Path
import tomllib

from .discovery import StartupError, selected


def load_config(path):
    try:
        with path.open("rb") as stream:
            doc = tomllib.load(stream)
    except (tomllib.TOMLDecodeError, UnicodeError):
        raise StartupError("invalid_config", "expected UTF-8 TOML") from None
    except OSError:
        raise StartupError("config_unavailable", "cannot read config file") from None
    run = doc.get("run")
    if not isinstance(run, dict):
        raise StartupError("invalid_config", "expected [run] table")
    if not isinstance(doc.get("plugin", {}), dict):
        raise StartupError("invalid_config", "expected [plugin] table")
    if set(doc) - {"run", "plugin"}:
        raise StartupError("invalid_config", "unknown top-level field")
    allowed = {"protocol", "ready", "trace", "host", "port", "trace_budget", "transport"}
    if set(run) - allowed:
        raise StartupError("invalid_config", "unknown field in [run]")
    for key in ("protocol", "ready", "trace"):
        if not isinstance(run.get(key), str) or not run[key].strip():
            raise StartupError("invalid_config", f"run.{key} requires a non-empty string")
    if run.get("transport", "udp") not in ("udp", "tcp"):
        raise StartupError("invalid_config", "run.transport must be udp or tcp")
    port = run.get("port", 0)
    if type(port) is not int or not 0 <= port <= 65535:
        raise StartupError("invalid_config", "run.port must be an integer in 0..65535")
    budget = run.get("trace_budget", 1024)
    if type(budget) is not int or budget < 1024:
        raise StartupError("invalid_config", "run.trace_budget must be an integer >= 1024")
    host = run.get("host", "127.0.0.1")
    try:
        local = isinstance(host, str) and ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        local = False
    if not local:
        raise StartupError("invalid_config", "run.host requires a loopback IPv4 address")
    directory = path.resolve().parent
    ready, trace = (directory / run[key] for key in ("ready", "trace"))
    partial = Path(str(trace) + ".partial")
    if ready.resolve() in (trace.resolve(), partial.resolve()):
        raise StartupError("invalid_config", "run.ready and run.trace require distinct paths")
    for field, target in (("ready", ready), ("trace", trace), ("trace", partial)):
        if not target.parent.is_dir():
            raise StartupError("invalid_config", f"run.{field} parent directory is missing")
        if target.exists():
            raise StartupError("output_exists", f"choose a new run.{field} path")
    entry = selected(run["protocol"])
    return run, doc.get("plugin", {}), entry
