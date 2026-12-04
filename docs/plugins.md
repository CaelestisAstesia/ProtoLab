# 开发宿主 v1 协议插件

将插件发布为独立 Python 分发包，并声明经过验证的宿主版本范围。下面是可构建、可安装的最小示例所使用的入口。插件名必须在同一环境中唯一。

```toml
[project.entry-points."protolab.protocols.v1"]
contract-probe = "host_probe:create"
```

同步工厂 `create(options: dict, directory: Path)` 每次运行创建新对象。options 来自 TOML 的 `[plugin]`，directory 是配置文件所在目录，供解析相对路径。插件在宿主进程内执行，仅安装信任的分发包。

| 调用 | 合约 |
|---|---|
| `capabilities` | 字典，键是动作名，值描述动作及其 inputSchema。插件负责校验参数。 |
| `await start(services)` | 可选，在开始接收报文前调用。services 提供 emit、send 和 spawn，send 的目标须已向实例发送过数据。 |
| `await receive(datagram)` | 返回 SDK 的 Decision。reply 为 bytes 表示回包，为 None 表示静默。同一对端的报文按序处理，不同对端可以并发。 |
| `await invoke(action, arguments)` | 返回可 JSON 序列化的字典。参数不合法可抛出 ValueError，宿主将该动作标记为 rejected。 |
| `await close()` | 释放资源，并能处理只完成了部分初始化的情况。通过 services.spawn 注册的后台任务由宿主取消。 |

SDK 的主版本体现在 entry point 组名中，运行状态的 sdkMajor 标明所用主版本。插件版本由插件分发包独立维护。宿主会拒绝同一 ID 的多个提供者；protocols list 可以查看分发包名及版本。工厂异常以 plugin_init_failed 呈现，避免返回配置原值。处理报文时的意外异常会结束本次运行。

[完整示例](../tests/plugin/)同时用作外部 wheel 验收。开发时，在干净虚拟环境里安装宿主 wheel 和 MCP extra，然后构建并安装插件：

```sh
python -m pip wheel --no-deps tests/plugin -w probe-dist
python -m pip install probe-dist/*.whl
python -m unittest discover -s tests -v
```

测试插件只安装在验收环境，宿主 wheel 仅内置 echo。上游插件可复用同样的流程，以自己的动作、请求和响应替换测试断言。

## TCP 字节流

原有 v1 插件默认使用 UDP。支持字节流的插件可声明 `transports = ("udp", "tcp")`。配置 `run.transport = "tcp"` 后，每个 receive 调用携带该连接按序读到的一段字节（最多 65507 字节）。应用协议可以按 peer 缓存并自行分帧；不同连接可并发。可选异步钩子 `disconnected(peer)` 用于在 EOF、断开或停机时释放连接状态。TCP 发送只面向已有连接。收到对端写入半关闭后，宿主处理已读取的数据并关闭连接。
