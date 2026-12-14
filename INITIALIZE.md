# 初始化与手动升级 DemoVideoMaker

只需本清单、Python 3.11+（含 venv、pip）和网络。只安装 GitHub 最新正式 Release 的 wheel；
不使用 Git、源码压缩包、仓库脚本或本地构建。任一步失败立即停止并报告原因，不回退、不自动升级。
不创建项目、不录制或发布、不删除旧安装或数据、不改无关配置。

## 1. 下载、校验并安装 CLI

将下段原样保存到临时目录的 `install.py`，在该目录运行 **Windows** `python -I install.py`
或 **macOS/Linux** `python3 -I install.py`。如需指定原数据目录，在命令末尾追加其绝对路径（加引号）。
使用系统 Python，不要使用旧安装中的解释器。GitHub API 的附件 `digest` 必须与下载内容匹配。

```python
import hashlib, json, os, re, subprocess, sys, tempfile, venv
from pathlib import Path
from urllib.request import urlopen

if sys.version_info < (3, 11):
    sys.exit("Python 3.11+ required")
root = Path(sys.argv[1] if len(sys.argv) > 1 else "~/.demovideo-maker").expanduser().resolve()
repo = "agentic-lib/demo-video-maker"
with urlopen(f"https://api.github.com/repos/{repo}/releases/latest", timeout=30) as response:
    release = json.load(response)
tag = release["tag_name"]
if release["draft"] or release["prerelease"] or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
    sys.exit(f"Not a stable release: {tag}")
name = f"demovideo_maker-{tag[1:]}-py3-none-any.whl"
assets = [a for a in release["assets"] if a["name"] == name and a["state"] == "uploaded"]
if len(assets) != 1 or not re.fullmatch("sha256:[0-9a-f]{64}", assets[0].get("digest") or ""):
    sys.exit(f"{tag}: missing unique {name} or SHA-256 digest; installation unchanged")
with urlopen(f"https://github.com/{repo}/releases/download/{tag}/{name}", timeout=60) as response:
    payload = response.read()
digest = "sha256:" + hashlib.sha256(payload).hexdigest()
if digest != assets[0]["digest"]:
    sys.exit(f"{name}: SHA-256 mismatch; installation unchanged")
env = root / "runtime" / tag
windows = os.name == "nt"
bin_dir = env / ("Scripts" if windows else "bin")
python = bin_dir / ("python.exe" if windows else "python")
with tempfile.TemporaryDirectory() as tmp:
    wheel = Path(tmp) / name
    wheel.write_bytes(payload)
    if not python.is_file():
        venv.create(env, with_pip=True, symlinks=not windows)
    subprocess.run([python, "-I", "-m", "pip", "--isolated", "install", "--no-index",
                    "--no-deps", "--only-binary=:all:", str(wheel)], check=True)
cli = bin_dir / ("demovideo.exe" if windows else "demovideo")
print(tag, digest, "CLI:", cli, "Data:", root)
```

## 2. 初始化能力

以下 `<demovideo>` 和 `<data-dir>` 用输出的 CLI 和数据目录绝对路径替换（有空格时加引号，PowerShell 用 `&` 调用）。
升级沿用原数据目录（默认 `~/.demovideo-maker`，Windows 为 `%USERPROFILE%\.demovideo-maker`），
保留项目、偏好、`tools/python` 和旧 `repo/.venv`。沿用已有 UI 和客户端；首次安装支持 MCP Apps 选 `mcp-apps`，否则选 `web`。

```text
<demovideo> --data-dir <data-dir> init --client auto --ui <mcp-apps|web> --install capture media tts
```

能力包另从 Python 包索引下载，自动复用可用的 Edge/Chrome，否则下载 Playwright Chromium。缺少系统库时提示用户处理，不自动提权。

## 3. 更新宿主注册

1. `<demovideo> --data-dir <data-dir> skill install --to <宿主Skills父目录> --ui <mcp-apps|web> --update`
   自动备份旧 Skill，写入新 CLI 路径、数据目录和版本。保持自动匹配，不复制到全局提示词。
2. 仅 MCP Apps：`<demovideo> --data-dir <data-dir> mcp install --client <codex|copilot|vscode> [--config-path <path>] [CSP参数]`
   自动备份并更新 `demovideo-maker` 条目。对原先注册的每个目标沿用配置路径及宿主允许的 CSP：
   允许回环与 `blob:`/`data:` 用 `--csp-local-origin --csp-resource-domains blob:,data:`；
   仅允许后两者用 `--csp-resource-domains blob:,data:`；不允许声明则省略。

## 4. 检查并重启

```text
<demovideo> --data-dir <data-dir> doctor
<demovideo> --data-dir <data-dir> preferences show
<demovideo> --data-dir <data-dir> mcp check --client <codex|copilot|vscode> [--config-path <path>]
```

最后一条仅针对已注册的 MCP 目标，使用相同配置路径，确认新解释器完成 `initialize`、`tools/list`、`resources/read`。
汇报 Release Tag、SHA-256、CLI、数据目录、Skill、MCP 配置路径与 CSP、`available_browsers` 和三项能力状态；
提示用户**重启客户端或重载 MCP Server**。下次手动升级重复本清单。
