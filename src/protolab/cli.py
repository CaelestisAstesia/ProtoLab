"""CLI for installed protocol plugins and local simulator instances."""
import argparse
import json
from pathlib import Path
import sys
import os

from .client import open_control, request_path
from .configuration import load_config
from .discovery import StartupError


def show(document):
    print(json.dumps(document, ensure_ascii=False, allow_nan=False))


def parser():
    root = argparse.ArgumentParser(prog="protolab")
    commands = root.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("protocols").add_subparsers(required=True).add_parser("list")
    listing.add_argument("--json", action="store_true")
    bridge = commands.add_parser("mcp", help="通过 stdio 连接已有实例")
    bridge.add_argument("--instance", type=Path)
    manager = commands.add_parser("api", help="启动本地管理 API")
    manager.add_argument("--ready", type=Path, required=True)
    start = commands.add_parser("serve")
    start.add_argument("--config", required=True, type=Path)
    archive = commands.add_parser("trace").add_subparsers(dest="operation", required=True)
    verify = archive.add_parser("verify")
    verify.add_argument("path", type=Path)
    read = archive.add_parser("inspect")
    read.add_argument("path", type=Path)
    read.add_argument("--packet", type=int)
    read.add_argument("--after", type=int, default=0)
    recovery = archive.add_parser("recover")
    recovery.add_argument("path", type=Path)
    recovery.add_argument("--output", type=Path, required=True)
    for name in ("status", "describe", "events", "call", "request", "packet", "mark", "stop"):
        sub = commands.add_parser(name)
        sub.add_argument("--instance", type=Path, required=True, help="私有 ready 文件")
        if name == "mark":
            sub.add_argument("label")
        if name == "call":
            sub.add_argument("--input", type=Path, required=True)
        if name == "packet":
            sub.add_argument("number", type=int)
        if name == "request":
            sub.add_argument("id")
        if name == "events":
            sub.add_argument("--after", type=int, default=0)
            sub.add_argument("--limit", type=int, default=1024)
            sub.add_argument("--wait-seconds", type=float, default=0)
            sub.add_argument("--follow", action="store_true")
    return root


def run(args):
    if args.command == "api":
        from .management_http import serve_management
        serve_management(args.ready)
        return 0
    if args.command == "mcp":
        from .mcp_bridge import serve_stdio
        serve_stdio(args.instance)
        return 0
    if args.command == "protocols":
        from .management import protocols
        listing = protocols()
        rows = listing["protocols"]
        conflict = listing["error"] is not None
        if args.json:
            show(listing)
        else:
            for row in rows:
                print(f"{row['id']}  {row['package']} {row['version']}")
            if conflict:
                print("多个分发包声明了相同协议 ID。", file=sys.stderr)
        return int(conflict)
    if args.command == "trace":
        from .trace import inspect, records, recover
        if args.operation == "inspect":
            for event in records(args.path, packet=args.packet, after=args.after):
                show(event)
            return 0
        if args.operation == "recover":
            show(recover(args.path, args.output))
            return 0
        result = inspect(args.path)
        show(result)
        return int(not result["complete"])
    if args.command == "serve":
        from .control import serve
        from .runtime import Run
        settings, options, entry = load_config(args.config)
        directory = args.config.resolve().parent
        try:
            plugin = entry.load()(options, directory)
        except Exception:
            raise StartupError("plugin_init_failed", "check plugin installation and [plugin] options") from None
        transport = settings.get("transport", "udp")
        if transport == "tcp" and transport not in getattr(plugin, "transports", ()):
            raise StartupError("unsupported_transport", "plugin must declare TCP stream support")
        identity = {"protocol": entry.name, "distribution": entry.dist.name, "version": entry.dist.version,
                    "sdkMajor": 1, "traceSchema": 1, "observation": f"application_{transport}", "transport": transport}
        serve(Run(plugin, directory / settings["trace"], directory / settings["ready"],
                  settings.get("port", 0), settings.get("trace_budget"), identity,
                  settings.get("host", "127.0.0.1"), transport))
        return 0
    info = json.loads(args.instance.read_text())
    paths = {"status": "run", "describe": "capabilities", "stop": "stop", "mark": "marks", "call": "requests"}
    if args.command == "packet":
        path = f"packets/{args.number}"
    elif args.command == "request":
        path = request_path(args.id)
    elif args.command == "events":
        path = f"events?after={args.after}&limit={args.limit}&wait_seconds={args.wait_seconds}"
    else:
        path = paths[args.command]
    body = args.input.read_bytes() if args.command == "call" else None
    if args.command == "mark":
        body = json.dumps({"label": args.label}).encode()
    method = "POST" if args.command in ("stop", "call", "mark") else "GET"
    if args.command == "events" and args.follow:
        with open_control(info, path + "&follow=true", timeout=30) as response:
            for line in response:
                print(line.decode().rstrip(), flush=True)
        return 0
    timeout = 28 if args.command == "events" else 8
    with open_control(info, path, method=method, body=body, timeout=timeout) as response:
        result = json.load(response)
    show(result)
    return int(args.command == "call" and result.get("state") != "completed")


def main():
    args = parser().parse_args()
    try:
        return run(args)
    except StartupError as error:
        report = os.environ.get("_PROTOLAB_STARTUP_REPORT")
        if report and args.command == "serve":
            Path(report).write_text(json.dumps([error.code, error.detail]), encoding="utf-8")
        print(f"protolab: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(f"protolab: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
