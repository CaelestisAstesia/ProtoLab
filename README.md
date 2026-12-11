# ProtoLab

[English](README.en.md)

ProtoLab 是可扩展的本地 UDP/TCP Mock 服务器，提供命令行、HTTP API 和 MCP 接口。内置 echo 示例逐字节回送数据，并把收发事件记录为 Wireshark 可读的 pcapng。

## 支持的协议与插件

| 内置插件 | 协议 ID | 提供包 | 传输与行为 |
|---|---|---|---|
| [Echo](src/protolab/echo.py) | `echo` | `protolab` | 通过 IPv4 回环 UDP 回送数据报，或通过 TCP 回送字节流，宿主将收发记录写入 pcapng。 |

Echo 提供两个控制动作：

- `status` 返回累计收包数、当前对端的标识 `generation` 和标签。
- `fixture_message` 使用当前 `generation` 和十六进制数据 `hex` 向最近发来数据报的对端发送消息，可同时更新标签。

配置时将 `[run].protocol` 设为表中的协议 ID。安装第三方插件后，可用 `protolab protocols list` 查看当前环境支持的全部协议。

### 外部插件

[Dr.COM D520 v0.1.0](https://github.com/CaelestisAstesia/protolab-drcom-d520/releases/tag/v0.1.0) 由 Sidravia 维护，协议 ID 为 `drcom-d520`。将插件 wheel 与 ProtoLab v0.2.0 安装在同一 Python 环境即可发现。此组合已通过 Linux 回环 UDP 合成测试。

## 运行 echo

使用 Python 3.11 或更新版本。在源码目录执行：

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[mcp]'
protolab protocols list
protolab serve --config examples/echo/run.toml
```

在另一终端激活同一虚拟环境，然后执行以下命令。状态中的 endpoint 是本次运行的 UDP 地址和端口。

```sh
protolab status --instance examples/echo/instance.json
protolab describe --instance examples/echo/instance.json
```

让客户端读取实例公布的地址，发送第一条消息：

```sh
python - <<'PYTHON'
import json
import socket
from pathlib import Path
endpoint = json.loads(Path("examples/echo/instance.json").read_text())["endpoint"]
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
    client.settimeout(3)
    client.sendto(b"hello", tuple(endpoint))
    print(client.recv(128))  # b'hello'
PYTHON
```

停止后校验归档，并查看第一个报文：

```sh
protolab stop --instance examples/echo/instance.json
protolab trace verify examples/echo/echo.pcapng
protolab trace inspect examples/echo/echo.pcapng --packet 1
```

用 wheel 安装时，可在私有工作目录新建如下配置。准备好输出目录，每次运行使用新的 trace 文件名。

```toml
[run]
protocol = "echo"
port = 0
ready = "instance.json"
trace = "echo.pcapng"
```

## 运行 TCP echo

将上面的配置保存为 `tcp.toml`，在 `[run]` 中加入 `transport = "tcp"`，并选择新的归档名。执行 `protolab serve --config tcp.toml`。客户端使用 TCP 连接回环端点，可连续发送数据，收到的所有字节按原序返回。省略 transport 时默认使用 UDP。

TCP 提供字节流。插件按读取顺序收到数据块，一次写入可能分多次读取，多次写入也可能合并。需要消息边界的插件应自行分帧。pcapng 记录每次应用层读取和写入的内容，TCP 首部、重传和握手不在采集范围内。

## HTTP API

通过 `protolab api --ready manager.json` 启动回环管理服务。从私有描述文件读取 controlPort 和 token，访问对应回环端口，请求头使用 `Authorization: Bearer <token>`。以下路径均以 `/v1/` 开头，文件路径作为 URL 编码的查询参数传入。

| 请求 | 用途 |
|---|---|
| GET protocols | 列出可用协议 |
| POST runs?config=… | 启动配置，返回实例描述文件路径 |
| GET trace/verify、GET trace/inspect | 按 path 校验或读取归档，读取支持分页 |
| POST trace/recover | 从 path 恢复到新的 output 文件 |

实例描述文件提供独立的控制端口和令牌。GET run、capabilities、events、packets/{number} 可读取状态、动作、事件和近期报文。POST requests 提交包含 id、action、arguments 的动作，GET requests?identity=… 查询结果。POST marks 接受 label，POST stop 停止实例。描述文件只应由受信任的本机客户端读取。

## MCP 和插件

安装 mcp extra 后，以 `protolab mcp` 启动 stdio 服务。Codex 用户可在激活环境后运行：

```sh
codex mcp add protolab -- "$(command -v protolab)" mcp
```

使用 protocols 发现插件，start_run 启动配置，或用 attach_run 连接已有实例。在线工具支持调用动作、查询结果、查看事件与报文、添加标记和停止。trace_verify、trace_inspect 和 trace_recover 可在停机后处理归档。每个管理会话可托管一个实例，断开时自动关闭自己启动的进程。

协议插件通过 Python entry point 组 `protolab.protocols.v1` 注册。内置示例见 [echo 实现](src/protolab/echo.py)，接口见 [插件 SDK](src/protolab/sdk.py)。

事件查询支持 after、limit 和 wait_seconds（最多 20 秒）。返回的 nextCursor 用于续读，hasMore 表示当页后仍有数据，gap 表示早期事件已经离开在线缓冲区。CLI 对应参数为 `events --after N --limit N --wait-seconds N`，持续输出使用 `--follow`。

第三方插件的工厂签名、生命周期和独立 wheel 验收流程见[插件开发指南](docs/plugins.md)。

## 许可证

ProtoLab 使用 GNU Affero General Public License 第 3 版（AGPL-3.0-only）。完整条款见 [LICENSE](LICENSE)。

[更新日志](CHANGELOG.md)
