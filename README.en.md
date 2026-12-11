# ProtoLab

[简体中文](README.md)

ProtoLab is a local UDP and TCP mock server. Run a protocol plugin on IPv4 loopback, control it from the CLI, HTTP API or MCP, and inspect application traffic in Wireshark using the resulting pcapng archive.

## External plugins

[Dr.COM D520 v0.1.0](https://github.com/CaelestisAstesia/protolab-drcom-d520/releases/tag/v0.1.0) is maintained by Sidravia and registers as `drcom-d520`. Install its wheel in the same Python environment as ProtoLab v0.2.0. This combination has passed synthetic loopback UDP tests on Linux.

## Run the echo server

From a source checkout, create a Python 3.11+ environment and install the MCP extra if you need MCP:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[mcp]'
protolab protocols list
protolab serve --config examples/echo/run.toml
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1` in PowerShell. With a wheel installation, save the configuration below as `run.toml` and run `protolab serve --config run.toml`. Paths are relative to the configuration file. Choose a fresh trace name for each run.

```toml
[run]
protocol = "echo"
transport = "udp"
port = 0
ready = "instance.json"
trace = "echo.pcapng"
```

Echo is included in the host package. UDP echoes individual datagrams. With `transport = "tcp"`, echo returns the bytes of each connection in order. Existing configurations default to UDP. TCP reads may split or combine client writes, so plugins that need message boundaries must implement framing. The archive records application payloads. TCP handshakes and retransmissions require a network capture.

In a second terminal, run this Python snippet from the directory containing the configuration file. It reads the assigned port and works with either transport:

```python
import json
import socket
from pathlib import Path

run = json.loads(Path("instance.json").read_text())
endpoint = tuple(run["endpoint"])
if run.get("transport", "udp") == "tcp":
    with socket.create_connection(endpoint, timeout=3) as client:
        client.sendall(b"hello")
        with client.makefile("rb") as stream:
            print(stream.read(5))
else:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(3)
        client.sendto(b"hello", endpoint)
        print(client.recv(128))
```

From the same directory, inspect the instance and seal the trace:

```sh
protolab status --instance instance.json
protolab describe --instance instance.json
protolab stop --instance instance.json
protolab trace verify echo.pcapng
protolab trace inspect echo.pcapng --packet 1
```

Echo exposes two control actions. `status` returns the receive count, active peer generation and label. `fixture_message` takes the current generation and a hex payload, sends the bytes to that peer, and optionally updates its label.

## HTTP API

Start the loopback manager with `protolab api --ready manager.json`. Read its controlPort and token, and send `Authorization: Bearer <token>` to the corresponding loopback port. Keep descriptor files private. All routes below use the `/v1/` prefix and accept file paths as URL-encoded query parameters.

| Method and path | Purpose |
|---|---|
| GET protocols | List installed protocol plugins and distributions |
| POST runs?config=… | Start a run and return its descriptor path |
| GET trace/verify or trace/inspect | Verify or page through an archive by path |
| POST trace/recover | Recover complete blocks from path to a new output file |

Each run has its own control port and token. GET run, capabilities, events and packets/{number} expose status, actions, events and recent payloads. POST requests submits an action with id, action and arguments. GET requests?identity=… retrieves its result. POST marks adds a label and POST stop ends the run. Event queries accept after, limit and wait_seconds (up to 20). Continue with nextCursor, check hasMore for pending pages, and check gap for expired history. The CLI also supports continuous output with `events --follow`.

## MCP and plugins

Install the mcp extra and launch `protolab mcp` over stdio. To register it with Codex from an activated POSIX environment:

```sh
codex mcp add protolab -- "$(command -v protolab)" mcp
```

Use protocols to discover plugins, start_run to launch a configuration, or attach_run to connect to an existing instance. Each session owns at most one child and stops that child on disconnect. An attached instance remains under its original owner's control. MCP tools also support actions, results, events, payload inspection, marks, shutdown, archive verification, inspection and recovery.

External plugins register under the Python entry point group `protolab.protocols.v1`. TCP support is opt-in. See the [plugin guide (Chinese)](docs/plugins.md), [SDK](src/protolab/sdk.py) and [echo implementation](src/protolab/echo.py).

## License and release history

ProtoLab is licensed under [AGPL-3.0-only](LICENSE). See the [changelog](CHANGELOG.md) for release history.
