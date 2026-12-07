# 初始化与升级 DemoVideoMaker

请将 DemoVideoMaker 安装或手动升级为你可长期使用、可自动匹配用户请求的能力，实际完成以下操作。

> **设计原则（Release Tag 隔离 + 手动升级）**：DemoVideoMaker 通过 GitHub Release Tag（`v*`）向用户分发稳定版本，确保 `main` 分支上的日常开发 PR 不会直接影响普通用户。DemoVideoMaker **不做后台自动升级**；未来需要升级时，由用户再次发送本安装/升级指令手动检出新 Release Tag 并重启客户端。

## 1. 确定仓库来源并检出最新正式版 Release Tag

- **远程 GitHub 链接入口**（例如用户给出 `https://github.com/agentic-lib/demo-video-maker/blob/main/INITIALIZE.md`）：
  1. 从链接推导出 Git 仓库地址（`https://github.com/agentic-lib/demo-video-maker.git`）。
  2. 使用持久化本地目录作为安装目录（默认 `~/.demovideo-maker/repo`，Windows 为 `%USERPROFILE%\.demovideo-maker\repo`）：
     - 若目录不存在，先克隆仓库：`git clone https://github.com/agentic-lib/demo-video-maker.git <repo-dir>`；
     - 若目录已存在，进入该目录拉取最新标签：`git fetch --tags --prune`。
  3. **不要直接停留在 `main` 分支**。查询最新正式版 `v*` 语义化 Release Tag（优先 GitHub Latest Release 或 `git tag -l "v*" --sort=-v:refname` 的首条）：
     - macOS / Linux：`TAG=$(git tag -l "v*" --sort=-v:refname | head -n 1)`
     - Windows PowerShell：`$TAG = git tag -l "v*" --sort=-v:refname | Select-Object -First 1`
     - 检出该标签：`git checkout --detach "$TAG"`。
  4. **若仓库尚未发布任何 `v*` Release Tag**：明确告知用户当前没有正式 Release Tag，**仅在用户明确确认后**才使用 `main`（或用户显式指定的分支/Tag）。
- **本地仓库入口**（用户在本地仓库目录直接指向本文件）：
  - 以本文件所在目录为仓库根目录。若用户执行的是正式安装/升级且仓库包含 `v*` 标签，同样优先 `git fetch --tags` 并检出最新 `v*` Release Tag；若用户明确指示按当前本地分支调试安装，则保持当前工作树。

## 2. 安装包、正式数据目录与完整能力

- **正式数据目录**统一使用用户主目录下的 `~/.demovideo-maker`（Windows 为 `%USERPROFILE%\.demovideo-maker`），**绝不使用仓库测试目录**。
- 先阅读仓库内的 `README.md`、`docs/host-integration.md` 以及对应模式的 Skill 文件（MCP Apps 宿主读 `src/demovideo_maker/agent_skill/SKILL_MCP_APPS.md`，非 MCP Apps 宿主读 `src/demovideo_maker/agent_skill/SKILL.md`）。
- 按当前平台运行 `bootstrap` 脚本（默认安装完整必要能力 **`capture`、`media`、`tts`**；若当前宿主支持 MCP Apps 使用 `mcp-apps`，否则回退为 `web`；允许安装本包及必要依赖，不擅自提权）：
  - Windows PowerShell：
    ```powershell
    .\bootstrap.ps1 -DataDir "$env:USERPROFILE\.demovideo-maker" -Ui mcp-apps -Client auto
    ```
  - macOS / Linux：
    ```sh
    sh bootstrap.sh --data-dir "$HOME/.demovideo-maker" --ui mcp-apps --client auto
    ```
  - （非 MCP Apps 宿主将 `mcp-apps` 替换为 `web`。）

## 3. 安装持久化 Skill 并启用自动匹配

- 使用上述 `.venv` 中的 `demovideo` CLI 将最新版 Skill 安装到当前宿主实际支持的持久化 Skills 目录下的 `demo-video-maker/SKILL.md`，并保持自动匹配启用：
  - 支持 MCP Apps 的宿主：安装 `src/demovideo_maker/agent_skill/SKILL_MCP_APPS.md`（可用 `demovideo skill install --to <host-skills-dir> --ui mcp-apps`）；
  - 非 MCP Apps 宿主：安装 `src/demovideo_maker/agent_skill/SKILL.md`（可用 `demovideo skill install --to <host-skills-dir> --ui web`）。
- 若目标位置已有同名 Skill，**先备份再合并更新**，保留用户自定义内容与无关配置。
- 在安装后的 `SKILL.md` 中写入以下解析后的实际信息，确保新会话不依赖 `PATH` 或虚拟环境激活：
  - **CLI 完整路径**（如 `<repo-dir>/.venv/Scripts/demovideo.exe` 或 `<repo-dir>/.venv/bin/demovideo`）；
  - **正式数据目录**（`~/.demovideo-maker` 解析后的绝对路径）；
  - **当前安装的 Release Tag 与 commit SHA**。
- 制作流程由 Skill 提供，不复制到其他全局系统提示词中。

## 4. 注册 MCP Server 与 CSP 权限配置（MCP Apps 宿主）

若当前宿主支持 MCP Apps，使用 `demovideo mcp config` 生成配置，并将 `demovideo-maker` MCP Server 注册到当前宿主的 MCP 配置文件中（仅增改 `demovideo-maker` 条目，不动其他 MCP 配置）。

配置启动参数时，遵循 **「CSP 权限白名单与卡片播放优先级分离」** 原则：
- DemoVideoMaker 卡片内置四级自动回退播放链路（本地 HTTP Range 流 → MCP 分块 `blob:` → `data:` → 外链“点击打开本地预览”）；
- `demovideo mcp serve` 与 `demovideo mcp config` 提供可自由组合的 CSP 参数：`--csp-local-origin`、`--csp-resource-domains`、`--csp-connect-domains`；
- **应将当前宿主策略所允许的全部播放通道一并配入**，以便未来宿主策略变化时卡片仍能无缝回退：
  - 宿主同时允许本地回环与 `blob:`/`data:`：`demovideo mcp config --csp-local-origin --csp-resource-domains blob:,data:`
  - 宿主不允许本地回环但允许 `blob:`/`data:`：`demovideo mcp config --csp-resource-domains blob:,data:`
  - 宿主拒绝在 `ui.csp` 中声明上述条目：省略所有 `--csp-*` 参数（默认不输出 `ui.csp`）。

## 5. 诊断检查与重启收口

1. 使用解析后的 CLI 完整路径和正式数据目录执行诊断命令：
   - `<demovideo> --data-dir <data-dir> doctor`
   - `<demovideo> --data-dir <data-dir> client status`
   - `<demovideo> --data-dir <data-dir> preferences show`
2. 校验安装后的 Skill 文件可读且结构完整（注意：当前会话读过 Skill 不代表已验证跨会话自动发现）。
3. 核查宿主可控可见浏览器能力与 `capabilities.capture.available_browsers`，如实报告状态；不把安装 Chromium 当作宿主浏览器集成已完成，不绑定全局目标会话或发送测试消息。
4. **安全边界**：不修改无关配置、不创建制作项目、不录制或发布；若需停止旧工作台，先让用户保存草稿并确认后再停止，绝不删除项目数据；失败时报告具体错误，不修改业务代码绕过。
5. **最终向用户汇报**：
   - 实际安装的 **Release Tag / commit**、**仓库目录**、**CLI 完整路径**、**正式数据目录**；
   - **Skill 安装位置**、**MCP Server 注册结果与 CSP 参数**；
   - **可用浏览器通道（`available_browsers`）**、**能力诊断结果（`capture`/`media`/`tts`）及任何能力缺口**；
   - 明确提示用户：**请重启客户端（或重载 `demovideo-maker` MCP Server）**使新版配置、Skill 与 MCP 工具完全生效，避免新旧版本混跑；后续需要升级时再次发送安装/升级指令手动升级并重启客户端即可。

