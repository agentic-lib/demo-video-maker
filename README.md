# DemoVideoMaker

让用户自己的 Agent 制作 demo video，以独立 Web 工作台直接审阅和编辑成果。

**CLI-first，没有内置模型，没有另一个制作 Agent，也不需要预先启动常驻服务。**
Agent 按阶段 guidance 创作；CLI 保存工作流并执行媒体工具；用户在工作台修改、确认，
在已绑定的 Codex 会话中自动收到继续消息，无需再输入一次。未接入的客户端使用手动
继续。明确要求一键成片时，Agent 根据持久化策略连续执行。

## 当前可用能力

- 四步工作台：产品分析 → 故事大纲 → 分镜与素材 → 视频制作。
  内部仍保留五个执行阶段；分镜确认后制作素材，在同一页面逐镜预览、修改与重制，
  素材就绪后确认进入视频制作，不再单独打开素材页。
  功能清单、推荐功能、目标、产品使用者、视频受众与介绍方式在首个页面统一编辑、确认一次。
- Web 产品地址前置访问检查：Agent 先用用户可见、可操作的浏览器访问；若需登录，
  提示用户在该窗口登录并结束本轮。确认实际可访问后才开始分析，一键成片也不跳过登录。
- JSON CLI：创建/恢复项目、全局偏好（`preferences show/set`）、领取阶段任务、提交成果、对话编辑、修改请求、暂停/取消。
- SQLite 持久化：版本、确认记录、执行租约、幂等提交、过期提交保护、下游失效。
- 按需 Web：直接编辑功能、场景、大纲、分镜和素材映射，预览媒体；可单独保存草稿，
  也可一次点击保存、确认并通知绑定会话。
- 紧凑的阶段专用编辑器，隐藏证据、稳定 ID 等内部字段但保留原始数据；深浅主题切换，
  auto 跟随内嵌浏览器的颜色偏好，已知客户端主题可通过 workbench open --theme 指定。
  确认后自动显示下一步的 loading、最新成果与状态，未保存编辑不会被轮询覆盖。
- Codex 审阅只打开客户端右侧面板，不额外打开系统浏览器。CLI 返回 presentation 状态，
  Agent 不应再重复打开。产品访问/用户登录所需的可见浏览器不受此限制。
  同项目、同会话的工作台仍在线时直接复用并更新原页，不按阶段新建标签页；
  页面关闭或无响应时才重新打开，未保存输入不会因复用被清空。
- 视频修改意见支持视频调整、单镜头、全部分镜、故事大纲范围，按范围回退并通知 Agent；
  素材 claim 返回可复用映射与待制作镜头，避免单镜头修改导致全部重录。
- 最终视频通过校验后直接交付、阶段标绿，不再要求“确认并继续”。交付页仅提供视频
  预览与范围修改；提交修改后阶段转蓝，替换视频完成后再次标绿。
- 宿主适配接口：初始化选择客户端，打开审阅页时绑定项目会话；Codex IPC 实验性实现，
  Copilot 尚未接入。参见 [宿主集成](docs/host-integration.md)。
- 真实 Playwright 录制：执行 Agent 编写的脚本，保留原片、截图、操作时间和脚本。
- FFmpeg 素材处理：选段、变速、裁切、画幅适配；可编辑 JSON 配方。
- 语音合成（TTS）：基于 `edge-tts` 的隔离执行能力，支持音色查询、单段旁白及分镜时间对齐的多段旁白合成与自动拼轨，产出可直接传入 `video render` 的 `audio_asset_id`。
- 视频合成：图片/视频硬切时间线、可选完整音轨、MP4 导出、实际解码检查。
- 阶段包：复用 DemoVideo 的分析、选择、故事、分镜、素材和制作方法，适配新 CLI 契约。
- 依赖初始化、诊断和可选能力安装；可安装的 Agent Skill。

新项目采用 workflow v2；已有 v1 项目保留原六阶段、成果与批准历史，不静默迁移或重建。

Web 地址项目的 workflow next 会先返回 inspect_source。宿主 Agent 先参考 `demovideo doctor`
输出的 `capabilities.capture.available_browsers`，再按产品地址特征调用
`demovideo browser open <project-id> [--browser chromium|msedge|chrome]`（例如微软/Entra/Office/
SharePoint/企业 SSO 或仅限 Edge 的站点优先 `--browser msedge`，需要 Chrome 特性用 `--browser chrome`，
通用站点用 `--browser chromium`），通过返回的 `cdp_url` 连接独立可见浏览器窗口；不要在客户端内嵌
工作台浏览器登录产品。
同一产品 Origin + 同一浏览器通道默认跨项目复用本地登录 profile（`profile_scope="origin"`，
`shared_profile: true`），用户在同一个产品地址下新建项目时无需重复登录；仅当用户明确要求换账号
或重新登录时，才传 `--fresh-profile` 或 `--profile-scope project` 隔离并清空该项目独立登录态。
录制时 CLI 先关闭试用窗口，再以相同浏览器通道与绑定 profile 启动视频录制；保留 cookies、
localStorage、IndexedDB 和 sessionStorage。站点自身的登录过期仍可能要求重新登录。
使用 browser status/stop 查看或关闭产品浏览器。私有 profile 不注册为素材、不参与成片导出。
宿主 Agent 在这个可见浏览器里，
观察页面后调用 source report，输入 JSON 包含 state（ready/login_required）、browser_ref
（非敏感会话或标签页引用）、evidence（实际观察）。登录需求持久化为 await_login；
用户完成登录后，Agent 用同一浏览器会话复查，再报告 ready。CLI 不自行登录，也不会
将独立录制浏览器错误地当作已有登录会话。缺少可控可见浏览器时应报告能力缺口。

## 快速开始：安装或升级

把以下指令发给支持终端的 Agent：

```text
请严格按 https://github.com/agentic-lib/demo-video-maker/blob/main/INITIALIZE.md 安装或升级 DemoVideoMaker，校验最新正式 Release 的 wheel，安装完整能力并更新 Skill/MCP，汇报版本和重启说明。
```

[INITIALIZE.md](INITIALIZE.md) 是唯一安装入口。分发仓库只需保留此文件及 Release 附件；
用户不需要 Git、源码或构建工具。仅手动升级，升级后重启客户端或重载 MCP。

## 源码开发（非用户安装流程）

需要 Python 3.11+。业务核心与 Web 不依赖第三方 Python 包。

Windows PowerShell：

```powershell
./bootstrap.ps1
./.venv/Scripts/Activate.ps1
demovideo doctor
```

macOS / Linux（脚本已提供，需在对应平台单独验证）：

```shell
sh bootstrap.sh
. .venv/bin/activate
demovideo doctor
```

bootstrap 默认在仓库 .venv 安装本包，并初始化 `capture`、`media`、`tts` 完整能力；仅测试工作流可以使用
PowerShell 的 `-WorkflowOnly` 或 shell 的 `--workflow-only`。Linux Chromium 如缺系统库，
应由用户/管理员安装；初始化不自动提权修改操作系统。

也可以在自己的 Python 环境安装：

```shell
python -m pip install .
demovideo init
demovideo install --capability capture --capability media --capability tts
```

可选依赖安装在数据目录 tools/python 中；Chromium 使用 Playwright 管理的浏览器缓存。
不配置任何模型 API Key，不读取或接管宿主 Agent 的凭据。

## 维护者发布（仅在源码仓库执行）

1. 从干净的源码提交构建。同步 `pyproject.toml`、`src/demovideo_maker/__init__.py` 与正式标签 `vX.Y.Z`。
   在独立 Python 3.13 环境运行以下命令（替换版本号）。脚本固定构建时间和 setuptools，逐文件核对包内模块及资源，不发布。
   ```shell
   python -m pip install build==1.5.0
   python scripts/build_release.py vX.Y.Z
   python tests/test_release.py dist/demovideo_maker-X.Y.Z-py3-none-any.whl
   ```
2. 将该 wheel 原名上传到 `agentic-lib/demo-video-maker` 同名标签的草稿 Release。
   核对 GitHub 附件的 `digest` 与脚本输出的 `sha256:…` 完全一致，记录源码提交及摘要，再发布为最新正式版（非预发布）。
   不上传源码包，不替换已发布版本的附件。摘要校验依赖 GitHub 的发布权限与 HTTPS，并非独立签名。
3. **首次切换**：`v0.6.0` 没有附件，先准备并发布下一正式版及 wheel，再切换公开的 `INITIALIZE.md`；
   否则安装会按设计停止。将来源码迁走也继续向同一分发仓库上传附件。

### 开发环境手动加载 Skill

```shell
demovideo skill path
demovideo skill install --to <你的-agent-skills父目录>
```

安装目标必须显式指定；不会自动修改全局 Agent 配置，也不会覆盖已有同名 Skill。
不支持 Skill 的 Agent 可直接读取 skill path 返回的 SKILL.md。

### 交互模式：Web 工作台与 MCP Apps UI

DemoVideoMaker 同时提供两套相互独立、共享同一 `Core` 的交互界面，可在初始化或安装/加载 Skill 时选择：

- **`web`（默认）**：按需启动本地 Web 工作台（`demovideo workbench open`），支持 Codex 右侧面板与浏览器访问。
- **`mcp-apps`**：通过标准 stdio MCP Apps 服务（`demovideo mcp serve`）直接在支持 MCP Apps 的宿主（如 GitHub Copilot Desktop）中展示四步工作台，无需影响现有 Web 工作台；同时提供轻量 `inline` 交互卡片（`dvm_choose_review_mode` 一键选择「逐步骤审阅 / 一键成片」、`dvm_open_login_gate` 一键确认「已完成登录 / 不需要登录」），点选提交后自动折叠。
  - **四级自动回退播放链路**：所有视频预览（分镜素材与最终成片）内置「本地 HTTP Range 流（`dvm_ensure_local_preview` + `/media-stream/<token>`）→ MCP 分块 `blob:`（`dvm_read_asset_chunk`）→ `data:` URL → 外链“点击打开本地预览”」自动回退机制，同时保持编辑、重制与范围修改组件不变。
  - **零客户端硬编码的可组合 CSP 配置**：遵循「CSP 权限白名单与卡片播放优先级分离」原则，`demovideo mcp serve` 和 `demovideo mcp config` 支持自由组合 `--csp-local-origin`、`--csp-resource-domains`、`--csp-connect-domains`。注册到宿主时应把宿主策略允许的全部通道都配进去（例如 `--csp-local-origin --csp-resource-domains blob:,data:`，或不允许本地回环时仅配 `--csp-resource-domains blob:,data:`，默认省略则不输出 `ui.csp`），让卡片在宿主策略变化时仍可无缝回退。

```shell
# 初始化时指定交互模式（也可随时通过 demovideo ui setup 切换）
demovideo init --ui mcp-apps
demovideo ui status
demovideo mcp config
# 按当前宿主允许的 CSP 策略组合生成注册配置（示例）
demovideo mcp config --csp-local-origin --csp-resource-domains blob:,data:

# 安装或读取对应模式的 Skill
demovideo skill path --ui mcp-apps
demovideo skill install --to <你的-agent-skills父目录> --ui mcp-apps
```

## 工作流示例

```shell
demovideo project create --name "Example" --brief "做一个60秒产品演示" --source /path/to/project
demovideo workflow next <project-id>
demovideo stage claim <project-id> product_analysis
demovideo stage submit <execution-id> --input analysis.json
demovideo workbench open <project-id> --stage product_analysis
```

claim 返回完整 guidance、已确认输入版本及内容、当前修改要求、旧成果、输出 schema、
输出模板与工作目录。Agent 完成制作后提交结果，不是 CLI 内部调用模型完成阶段。

用户在 Web 保存、确认。之后 Agent 再调用 workflow next，读取新的权威状态。
普通模式返回 review 就停止创作并打开工作台；创建时显式传 --mode automatic，
则成功提交会按项目策略自动采用，Agent 可直接执行下一阶段。

Web 只有在 workbench open 时才启动；支持 --no-browser 仅返回链接。
服务停止、机器重启都不影响 CLI 从磁盘读取项目：

```shell
demovideo workbench stop
demovideo project show <project-id>
demovideo workflow next <project-id>
```

所有命令默认输出 UTF-8 JSON；--json 可省略。成功为 ok/data，失败为 ok/error 并非零退出。
stage submit/edit 的 --input -、媒体命令的 --spec - 可从 stdin 接收 JSON。
--data-dir 必须放在子命令前，或设置 DVM_DATA_DIR；默认数据目录为用户目录下的
.demovideo-maker。相同项目始终使用相同数据目录。

## 录制、处理与制作

Agent 编写可信本地 Python 脚本，定义以下函数；CLI 管理录制和上下文收尾：

```python
def run(page, context, output_dir):
    page.goto("http://127.0.0.1:3000")
    page.get_by_role("button", name="Generate report").click()
    page.get_by_text("Report ready", exact=True).wait_for()
```

以上仅示范调用形状；实际控件与就绪条件必须由 Agent 检查真实产品后确定。

```shell
demovideo capture run <project-id> --script capture.py
demovideo material process <project-id> --spec edit.json
demovideo tts voices --locale zh-CN
demovideo tts synthesize <project-id> --spec narration.json
demovideo video render <project-id> --spec timeline.json
```

narration.json：支持单段（`text`）或分镜多段（`segments` + `assemble`）旁白合成；
多段模式在 FFmpeg 可用时会自动按 `start_seconds`（或顺次加 `gap_seconds`）拼成一条
完整音轨，返回的 `audio.id` 可直接作为 `timeline.json` 的 `audio_asset_id`。

```json
{"voice":"zh-CN-XiaoxiaoNeural","rate":"+0%","pitch":"+0Hz","volume":"+0%","segments":[{"scene_id":"s1","text":"欢迎使用产品演示","start_seconds":0.0}],"assemble":true}
```

edit.json：duration 是源素材时长，输出时长随 speed 改变；该处理路径移除原音轨。

```json
{"source_asset_id":"asset_...","start":1,"duration":4,"speed":1,"width":1280,"height":720,"fps":30}
```

timeline.json：视频片段不会自动循环或冻结补长；图片则按明确的 duration 展示。
audio_asset_id 可选，提供独立完整音轨。内置合成不自动保留各视频片段的原声。

```json
{"width":1280,"height":720,"fps":30,"clips":[{"asset_id":"asset_...","start":0,"duration":4}]}
```

更丰富的动画、字幕和特效由 Agent 使用已获授权的本地工具实现，并保存源文件。
外部产物通过 asset add 登记，最终视频用 media inspect 真实解码后才能提交。
不要把当前简单渲染器说成具备自动字幕排版或任意动效能力。

## 编辑、恢复和交付

- Web 保存产生新修订，不等于确认。确认绑定准确修订，旧窗口提交会冲突。
- Agent 根据明确对话修改时，使用 stage edit；创作性意见使用 stage regenerate。
- 上游修改保留所有历史文件，但保守地使后续阶段需要重新执行；有效素材可复用。
- 执行租约默认 30 分钟，长任务用 stage heartbeat 续租。失败用 stage fail 标记。
- 重启后租约未过期但旧 Agent 已退出，检查外部状态后使用 stage recover，并写明原因。
  recover 只撤销旧执行的提交权，不会停止脚本或撤销外部写入。
- 完成后使用 project export --output delivery.zip，导出已登记成片、阶段 JSON、素材与源文件。
  导出 manifest 包含资产 ID、相对路径和哈希，不将整个工作区、浏览器登录态一起打包。

## 安全和首版边界

- 仅面向具备本地命令执行能力的可信 Agent；没有远程服务或 MCP。
  Codex 确认接续使用内部 IPC，依赖当前客户端版本，不是稳定公共 API。
- 工作台仅监听 127.0.0.1，使用会话凭据、Host/Origin 检查、同源写入和版本校验。
  workbench open 返回的本地链接含片段凭据，不要发布或转发给其他用户。
- 运行任意 capture 脚本拥有当前用户权限，不是 OS 安全沙箱。来源目录不等于任意授权。
- 媒体工具命令目前同步执行、记录 job 结果；不提供跨机器调度、脱离命令的后台任务接管，
  或运行中任务的完整取消管理。项目暂停/取消阻止新任务及成果提交，不保证终止已运行工具。
- 暂不支持多人实时协作、任意节点分支合并、自动语义质量评审或专业剪辑时间线。
- SQLite 与文件需要一同备份。崩溃可能留下未引用文件；暂不自动删除以免丢失可恢复内容。
- 适用单个本地 OS 用户；不是多租户安全边界。只有明确注册的素材会导出，但仍需用户确认
  文件内容不含凭据等敏感信息，系统不声称能自动识别所有秘密。

## 测试

```shell
python -m unittest discover -s tests -v
```

真实录制/处理/渲染测试需要先对测试数据目录初始化 capture/media，然后将
DVM_INTEGRATION_HOME 设置为该目录再运行测试。未设置时，媒体集成测试明确跳过。
真实工作台交互测试另需设置 DVM_BROWSER_TEST=1，并用装有 Playwright 的 Python 运行，
例如测试数据目录 tools/python 下的解释器；开发源码目录 src 应在 PYTHONPATH 中。
该测试会验证直接编辑、保存/确认分离、多窗口冲突、场景选择、分镜增删及移动端布局。

详见 docs/design.md 与 docs/stage-provenance.md。
