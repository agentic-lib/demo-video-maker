# CLI-first Agent 交互式 Demo Video

## 架构决定

本仓库从零实现产品形态，不复制旧产品的 Agent runner 或 Web 应用。
复用的是阶段方法、产物字段与制作约束。

| 部分 | 实现 | 生命周期 |
| --- | --- | --- |
| 阶段包 | guidance + schema + template | 安装时随包提供，领取时读取 |
| 用户 Agent | 自己分析、写脚本、调用媒体工具并判断效果 | 宿主管理 |
| 工作流核心 | 普通 Python Core 类，无模型调用 | 每次 CLI 调用或 Web 请求 |
| CLI | argparse + UTF-8 JSON envelope | 调用开始，操作完成后退出 |
| 工作台 | 构建好的静态 HTML/JS/CSS + loopback API | 按需启动，可显式停止 |
| 宿主适配器 | HostAdapter 接口；Codex 本地 IPC 实现 | 初始化检测，确认后短时投递 |
| 存储 | SQLite WAL + 不可变成果修订 + 受管文件 | 跨会话与重启 |

MCP 不在首版中。若需要，新增适配层直接调用 Core，不重写业务规则，也不转发给一个
必须预先启动的 HTTP 控制服务。当前 CLI 本身不依赖工作台服务。

## 执行协议

新项目 workflow v2 为五阶段：product_analysis、story_design、shot_script、
material_preparation、video_production。原产品分析与选择方法合并到首阶段：一个
成果存放完整功能清单、推荐子集、产品使用者、视频受众、目标与介绍方式，一页确认。
已创建的 v1 六阶段项目仍可按原契约继续，版本和历史不在升级时静默改写。

当 source 为 HTTP(S) 地址，新项目首先返回 inspect_source，不立即允许 claim 分析。
用户 Agent 用宿主的可控可见浏览器打开地址并判断登录需求，通过 source report 写入
实际观察与非敏感浏览器引用。需要登录时返回 await_login，提示用户在已打开的窗口
完成登录，Agent 结束本轮。用户返回后在同一会话复查，报告 ready 才能 claim。
这不是一个额外的成果审阅阶段；状态独立持久化，重启不丢失登录等待，一键成片也不绕过。
CLI 不负责浏览器推理或账号登录，报告来源仍是用户 Agent；不是对本地恶意进程的证明系统。

1. Agent 创建项目。模式 interactive/automatic 存入数据库，而不是只保存在聊天中。
2. workflow next 根据磁盘状态返回 execute/review/running/paused/cancelled/completed。
3. Agent claim 可执行阶段，得到执行令牌、输入修订向量、当前成果、guidance 和输出契约。
4. Agent 自己完成阶段；capture/material/video CLI 只是可追踪的确定性工具。
5. submit 校验执行令牌、租约、输入和产物，在事务中保存修订并打开审阅或按策略采用。
6. review 时按需打开工作台，Agent 结束当前轮。Web 修改直接写同一数据库。
7. 用户点击确认，未保存修改、批准记录与继续请求在同一事务落盘。提交后宿主适配器
   将继续消息发往打开工作台时绑定的会话；Agent 新一轮读取 workflow next 再领取。
   Agent 不保持等待；不支持的宿主仍需用户手动继续。见 [宿主集成](host-integration.md)。

录制、选段、合成不是控制器在后台独立执行的计划。工具命令当前同步运行，Agent 对它们
进行有限的检查与迭代，最终通过 stage submit 提交阶段成果。

## 三条输入通道

工作台是四个展示步骤而非数据库阶段的直接列表。产品分析仅编辑功能清单和介绍方式；
故事页编辑大纲、按介绍方式展示可选场景；分镜与素材共用一个逐镜编辑器，先批准分镜、
后制作素材并审阅，不跨过分镜批准边界。视频页显示制作中状态、视频预览及范围修改意见。
底层五阶段保留独立修订、租约与输入向量，不用纯前端状态假装素材已完成。

project 返回 scene_materials：基于素材修订对应的 shot_script 输入逐镜比较，只有上游
上下文不变且分镜内容相同才可复用。material claim 校验可复用资产哈希，返回
reusable_materials/pending_scene_ids；Agent 提交完整映射而非丢掉未修改的镜头。

范围修改通过 Core.request_change 与 HTTP /changes 共用事务：验证视频版本与绑定、
保存不可变修订快照和修改范围、使相关下游失效、写入继续请求。视频范围只回退制作，
单镜头/全部分镜回退分镜，故事范围回退故事。单镜头提交校验其他镜头与顺序未改。
继续请求的 intent 区分确认与修改，发送前分别复查 accepted revision 或待执行 revision；
同一修改 request ID 幂等，不绕过原有 outbox 的失败/unknown 处理。

页面确认后自动跟随当前执行组，持续读取最新状态；制作期间显示 waiting，产物到达后
自动加载。手动查看历史组不被抢走；本地草稿或修改意见有未保存输入时保留，不静默覆盖。
主题支持显式客户端主题、内嵌浏览器颜色偏好与用户覆盖。未声称所有宿主都有主题 API。

- Agent 结果：CLI → Core.submit → revisions/stages/events。
- Web 编辑确认：HTTP API → Core.edit/confirm → 相同 revisions/stages/events。
- 用户聊天：Agent 解释明确要求 → CLI edit/regenerate/update → 同一 Core。

Agent 没有公开的 confirm CLI。交互模式必须由 Web 用户确认；自动采用必须由明确项目
策略授权。该规则防止误操作，不构成对拥有本地文件读写权的恶意进程的隔离。

## 状态和事务

阶段状态为 locked、ready、running、awaiting_review、accepted。
前置阶段 accepted 后才可 claim；submit 不允许跳过依赖。
lease + execution_id 阻止并发领取和旧 worker 发布；heartbeat 延长租约。
重启后租约到期可恢复，或在确认旧执行退出且检查外部状态后显式 recover。

一次 submit 或 confirm 在同一 SQLite 写事务内更新成果指针、执行结果和事件。
创建请求用 request ID 幂等；submit 用 execution ID 幂等；确认同一有效修订可重复调用。
同幂等标识携带不同内容会冲突，不静默接受。

## 版本与编辑

- 修订内容不可变。stages.revision 是当前草稿，accepted_revision 是当前有效采用版本。
- 保存携带 base_revision。过期写入返回冲突，页面保留本地未保存内容，不覆盖服务器。
- 保存允许不完整草稿；提交和确认采用严格 schema 与关联校验。
- 确认只能作用于当前待审修订。修改后旧确认失效，下一任务读取用户最新确认的内容。
- 首版按顺序工作流保守失效全部下游；旧修订和资产保留，可供 Agent 判断复用。
- 用户修改期间正在运行的下游执行被撤销提交权，但不假装能撤销已发生的外部操作。
- 变更简报使全部阶段重新执行；只变更审阅模式不使输入内容失效，也不批准已有待审稿。

## 文件与媒体

每个 execution/job 有独立目录。资产先复制到暂存文件，再原子发布并登记数据库。
正式资产不原位覆盖，通过 ID 和哈希引用；提交关键媒体时检查完整性。
文件和数据库不是跨介质事务，孤立输出可能存在，但不会自动显示为已登记成果。

录制在关闭浏览器 context 后收集实际视频，失败的 partial 输出不标成可用素材。
编辑保留原片与配方。视频合成先规范化片段再硬切，不能让短素材偷偷循环或冻结补长。
最终视频必须经过真实解码；该检查不代表叙事质量、产品真实性或画面可读性已自动评审。

## 工作台生命周期与安全

workbench open 校验已有实例，不存在则后台启动同一 Python 包，等待就绪后返回带片段
凭据的本地地址。前端交换同源会话，并从地址栏移除片段。媒体访问受会话保护，支持 Range。
停止时使用鉴权接口，不根据一个可能被复用的 PID 直接杀进程。

服务仅 loopback，校验精确 Host/Origin，拒绝跨站写操作；素材 HTML/SVG 等不作为活动
网页渲染。前端用 DOM textContent 展示内容，具有 CSP；没有第三方远程脚本依赖。
这不是 OS 沙箱或多租户服务，可信 capture 脚本仍需遵守用户授权。

## 当前边界

已实现可测试闭环，Codex 宿主接续为实验性内部 IPC 适配。暂未实现：MCP、远程执行、
Copilot 接续、通用后台任务队列、完整运行中取消、多人 CRDT、细粒度依赖图失效、任意动效引擎、
自动 TTS/字幕和工程迁移。已有的公开 schema、输入版本和核心方法为后续适配留出边界。
