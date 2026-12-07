# 单次确认与宿主接续

## 接口和生命周期

HostAdapter 提供 context（读取合法宿主环境）、probe（只读能力检测）、
send_continue（向明确会话投递固定继续消息）。HostService 负责选择、绑定和投递，
不运行模型，不执行下一阶段，也不是第二个制作 Agent。

初始化执行 demovideo init --client auto，已有安装执行 client setup --type auto。
这里只持久化适配器类型，绝不把初始化会话设为所有项目的全局目标。
每次 Agent 调用 workbench open 时，从真实宿主环境取得连接与当前会话；
绑定记录归属于项目，并具有不可变 binding ID。CLI 返回可公开的会话和能力状态。
普通终端只能复用已存在且仍可用的连接；不猜测其他会话。

工作台依旧按需启动；确认后启动短时投递线程和 Node helper，不需要另一个常驻桥接服务。
Agent 展示审阅页后结束当前轮，不轮询等待用户。Web 在收到投递回执后展示状态。
宿主接受消息不代表 Agent 已完成制作；Agent 必须重新读取持久化 workflow next。

## 一次点击的事务

确认请求带 base revision、页面当前完整成果、预期 binding ID 和 request ID。
Core 在一个 SQLite 事务中：检查版本与绑定 → 严格校验 → 保存新修订（如有修改）
→ 使下游失效 → 批准该修订 → 刷新阶段状态 → 写入持久化 continuation outbox。
HTTP 处理器只在事务提交后调度投递。普通“保存草稿”不批准，不发消息。
最终交付全部完成或项目暂停时，不发送不必要的下一阶段请求。

相同 request ID 和内容的重试返回同一修订与投递记录；变更请求内容会冲突。
同一项目/确认修订/绑定最多一个投递记录。并发发送通过 SQLite claim 保证只领取一次。
重绑使尚未发送的旧请求失效，不重定向到新会话；旧页面需重新加载核对。
投递开始后无法保证撤销，已发送消息不会被工作台“取消”。

## 故障和隐私

状态为 pending、dispatching、sent、failed、unknown、superseded。
客户端拒绝/不可用不会回滚已经保存并确认的成果，页面提示手动继续。
连接丢失或服务在发送期间退出视为 unknown，禁止盲目重发，以免重复运行 Agent。
服务重启恢复 pending；dispatching 转为 unknown。此实现不是跨宿主的 exactly-once 协议。
不提供无限重试；用户先检查目标会话再手动继续。

连接上下文只留在用户本地 SQLite，不进入项目 JSON、CLI 输出、事件或交付导出。
它不是凭据保险库；数据目录与备份需按本地可信应用保护。数据库备份可能含旧连接元数据。
网页不能上传 IPC 地址、替换目标会话、指定工具或拼接任意宿主命令。
客户端重启后先保存草稿，再从目标 Agent 会话重开工作台刷新绑定。
更新代码后不要自动重启已有审阅页服务，以免丢失用户未保存修改。

## 已接入边界

Codex 的 workbench open 通过同一个窄 IPC helper 调用 open_in_codex，把返回的本地
页面首次打开。之后页面轮询携带独立 view ID 和首次绑定 ID，服务仅缓存短时在线状态。
再次 open 同项目、同绑定时先请求已有页面更新阶段与数据，并等待短时接收回执；
收到回执则返回 presentation.reused=true，不再调用打开面板。页面关闭、无响应、
换会话或不同项目则正常打开。复用不是强制 reload，未保存输入保留，保存后再切换。
页面存在性不充当工作流状态，服务重启后须重新登记，旧租约不会误报已有页面。

无法复用时，适配器把本地
URL 打开在绑定会话右侧。不会再同时调用系统 webbrowser.open；失败时返回明确
presentation 状态，让 Agent 使用客户端面板工具降级，而非弹出外部浏览器。
--no-browser 禁止自动打开任何面板，仍返回链接；--theme dark/light 传递已知宿主主题，
auto 跟随内嵌浏览器 prefers-color-scheme，用户也可手动切换。

Codex 使用本机内置 app-tools 的 length-prefixed JSON IPC，继承合法宿主连接环境；
发送固定 send_message_to_thread 调用。此协议已做本机独立进程与停止会话自接续验证，
但属于内部、版本敏感实现，不是公开稳定 App Server API，也未验证所有忙碌会话排队语义。
探测失败明确降级，不声称全版本兼容。

Copilot 当前返回 unsupported。未来适配只需实现上述接口并验证会话定位、投递回执
和恢复语义，不改写 CLI、阶段包或工作流状态机。

## MCP Apps CSP 参数化配置（零客户端硬编码）

MCP Apps 模式下，**CSP 权限白名单与卡片播放优先级相互分离**：

- **卡片内建四级自动回退播放链路**：本地 HTTP Range 流（`http://127.0.0.1:<port>/media-stream/<token>`）
  → MCP 分块 `blob:`（`dvm_read_asset_chunk`）→ `data:` URL → 外链预览（“点击打开本地预览”）。
- **服务侧零客户端硬编码，按需组合声明 `ui.csp`**：`demovideo mcp serve` 与 `demovideo mcp config`
  支持以下可自由组合的参数：
  - `--csp-local-origin`：动态将本地 `workbench serve` 的精确回环 origin（`http://127.0.0.1:<port>`，不含通配符）加入 `ui.csp.resourceDomains` 与 `ui.csp.connectDomains`；
  - `--csp-resource-domains`（逗号分隔或可多次传入，如 `--csp-resource-domains blob:,data:`）：将指定 scheme/origin 加入 `ui.csp.resourceDomains`；
  - `--csp-connect-domains`（逗号分隔或可多次传入）：将指定 origin 加入 `ui.csp.connectDomains`。
- **配置原则**：为宿主注册 `demovideo mcp serve` 时，应把当前宿主策略所允许的播放通道**全部配进去**
  （例如同时允许本地回环与 `blob:`/`data:` 时传 `--csp-local-origin --csp-resource-domains blob:,data:`；
  仅允许 `blob:`/`data:` 时传 `--csp-resource-domains blob:,data:`；若宿主拒绝声明这些条目则省略所有 CSP 参数，
  默认不输出 `ui.csp` 也不阻塞 `resources/read`）。这样即使未来宿主策略变更导致某一通道失效，卡片仍可自动回退到其他已放行通道。

验证历史见 [Codex 客户端验证](codex-client-verification.md)。
