# 初始化与升级 DemoVideoMaker

按以下 4 步直接完成 DemoVideoMaker 的安装或手动升级（本清单自包含，安装阶段无需额外通读仓库文档）。

> **版本与安全边界**：DemoVideoMaker 通过 GitHub Release Tag（`v*`）分发稳定版，**不做后台自动升级**；仅修改 DemoVideoMaker 自身目录与配置，不修改无关配置、不创建项目、不录制或发布、不删除已有数据。

## 1. 检出最新正式版 Release Tag

- **远程安装/升级**（持久化目录默认 `~/.demovideo-maker/repo`，Windows 为 `%USERPROFILE%\.demovideo-maker\repo`）：
  - 目录不存在：`git clone https://github.com/agentic-lib/demo-video-maker.git <repo-dir>`
  - 目录已存在：进入 `<repo-dir>` 执行 `git fetch --tags --prune`
  - 查最新正式版 Tag 并分离检出（**不要直接停留在 `main`**）：
    - Windows PowerShell：`$TAG = git tag -l "v*" --sort=-v:refname | Select-Object -First 1; git checkout --detach $TAG`
    - macOS / Linux：`TAG=$(git tag -l "v*" --sort=-v:refname | head -n 1) && git checkout --detach "$TAG"`
  - 若尚无任何 `v*` Tag，明确告知用户，仅在用户确认后才使用 `main` 或指定引用。
- **本地仓库安装**：以本文件所在目录为 `<repo-dir>`；正式安装/升级同样优先检出最新 `v*` Tag，仅在用户明确指示调试当前分支时保留工作树。

## 2. 运行 Bootstrap 安装包与必要能力

正式数据目录统一为 `~/.demovideo-maker`（Windows 为 `%USERPROFILE%\.demovideo-maker`）。默认安装 `capture`、`media`、`tts`；若本机已有 Edge/Chrome，会自动复用并跳过 ~330MB Playwright Chromium 下载（支持 MCP Apps 的宿主用 `mcp-apps`，否则用 `web`）：

- Windows PowerShell：
  ```powershell
  .\bootstrap.ps1 -DataDir "$env:USERPROFILE\.demovideo-maker" -Ui mcp-apps -Client auto
  ```
- macOS / Linux：
  ```sh
  sh bootstrap.sh --data-dir "$HOME/.demovideo-maker" --ui mcp-apps --client auto
  ```

记下 `.venv` 中的 CLI 完整路径（Windows：`<repo-dir>\.venv\Scripts\demovideo.exe`；macOS/Linux：`<repo-dir>/.venv/bin/demovideo`）。

## 3. 确定性安装/更新 Skill 与 MCP 配置

1. **安装/更新持久化 Skill**（自动备份旧目录并在 `SKILL.md` 顶部写入 CLI 完整路径、数据目录和版本信息）：
   ```sh
   <demovideo> --data-dir <data-dir> skill install --to <宿主Skills目录> --ui <mcp-apps|web> --update
   ```
   - 保持自动匹配启用，不要把 Skill 内容复制到其他全局系统提示词中。

2. **注册/更新 MCP Server（仅 MCP Apps 宿主）**：
   ```sh
   <demovideo> --data-dir <data-dir> mcp install --client <codex|copilot|vscode> [CSP参数]
   ```
   - 该命令会自动备份原配置并幂等写入 `demovideo-maker` 条目（保留其他无关配置）；如需自定义文件位置可加 `--config-path <path>`。
   - **CSP 参数**（将当前宿主策略允许的全部通道一并配入，卡片内置自动回退）：
     - 允许本地回环与 `blob:`/`data:`：`--csp-local-origin --csp-resource-domains blob:,data:`
     - 仅允许 `blob:`/`data:`：`--csp-resource-domains blob:,data:`
     - 宿主拒绝在 `ui.csp` 声明上述项：省略所有 `--csp-*` 参数。

## 4. 诊断检查与重启收口

1. 运行诊断与握手自检命令：
   - `<demovideo> --data-dir <data-dir> doctor`
   - `<demovideo> --data-dir <data-dir> preferences show`
   - `<demovideo> --data-dir <data-dir> mcp check --client <codex|copilot|vscode>`（MCP Apps 宿主，验证实际配置可拉起并完成 `initialize` / `tools/list` / `resources/read` 握手）
2. 向用户汇报：实际安装的 **Release Tag / commit**、**CLI 完整路径**、**数据目录**、**Skill 路径**、**MCP 配置路径与 CSP 参数**、**可用浏览器（`available_browsers`）与能力状态（`capture`/`media`/`tts`）**。
3. 明确提示用户：**请重启客户端（或重载 `demovideo-maker` MCP Server）**使新版配置、Skill 与 MCP 工具生效；后续需要升级时再次发送安装/升级指令手动升级并重启客户端即可。


