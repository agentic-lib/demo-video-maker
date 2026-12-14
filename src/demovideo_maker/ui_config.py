"""Independent UI interaction mode configuration (web vs mcp-apps)."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

from . import __version__
from .core import dumps
from .errors import DomainError, require

UI_MODES = ("web", "mcp-apps")
DEFAULT_UI_MODE = "web"
MCP_INSTALL_CLIENTS = ("codex", "copilot", "vscode")


def ui_config_path(core):
    return core.root / "ui.json"


def _read_ui_data(core):
    try:
        data = json.loads(ui_config_path(core).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _write_ui_data(core, data):
    core.root.mkdir(parents=True, exist_ok=True)
    ui_config_path(core).write_text(dumps(data), encoding="utf-8")


def get_ui_mode(core):
    mode = _read_ui_data(core).get("mode", DEFAULT_UI_MODE)
    return mode if mode in UI_MODES else DEFAULT_UI_MODE


def set_ui_mode(core, mode):
    require(mode in UI_MODES, "INVALID_INPUT", f"Unknown UI mode '{mode}'. Choose from: {', '.join(UI_MODES)}.")
    data = _read_ui_data(core)
    data["mode"] = mode
    _write_ui_data(core, data)
    return ui_status(core)


def ui_status(core):
    data = _read_ui_data(core)
    mode = data.get("mode", DEFAULT_UI_MODE)
    if mode not in UI_MODES:
        mode = DEFAULT_UI_MODE
    if mode == "mcp-apps":
        recorded = data.get("mcp_server")
        if isinstance(recorded, dict) and recorded.get("command") and isinstance(recorded.get("args"), list):
            mcp_server = dict(recorded)
        else:
            mcp_server = mcp_server_config(core)
        result = {
            "mode": "mcp-apps",
            "available_modes": list(UI_MODES),
            "description": "MCP Apps inline/side-panel UI via `demovideo mcp serve`; local Web workbench remains independently available.",
            "mcp_server": mcp_server,
        }
        installed_clients = data.get("installed_clients")
        if isinstance(installed_clients, dict) and installed_clients:
            result["installed_clients"] = installed_clients
        return result
    return {
        "mode": "web",
        "available_modes": list(UI_MODES),
        "description": "On-demand local Web workbench via `demovideo workbench open`; MCP Apps UI remains independently available.",
    }


def normalize_csp_domains(values):
    """Split comma-separated or repeatable CSP domain/scheme entries and deduplicate preserving order."""
    if not values:
        return []
    raw_items = [values] if isinstance(values, str) else list(values)
    result = []
    seen = set()
    for item in raw_items:
        if not item:
            continue
        for part in str(item).split(","):
            entry = part.strip()
            if entry and entry not in seen:
                seen.add(entry)
                result.append(entry)
    return result


def _python_executable():
    # Resolving a POSIX venv symlink would launch the base Python without the wheel.
    return Path(sys.executable).absolute()


def mcp_server_config(core, *, csp_local_origin=False, csp_resource_domains=None, csp_connect_domains=None):
    args = ["-m", "demovideo_maker", "--data-dir", str(core.root), "mcp", "serve"]
    if csp_local_origin:
        args.append("--csp-local-origin")
    resource_domains = normalize_csp_domains(csp_resource_domains)
    if resource_domains:
        args.extend(["--csp-resource-domains", ",".join(resource_domains)])
    connect_domains = normalize_csp_domains(csp_connect_domains)
    if connect_domains:
        args.extend(["--csp-connect-domains", ",".join(connect_domains)])
    return {
        "command": str(_python_executable()),
        "args": args,
    }


def _backup_timestamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _detect_repo_root():
    here = Path(__file__).resolve()
    for parent in here.parents[:4]:
        if (parent / "pyproject.toml").is_file() or (parent / ".git").exists():
            return parent
    return None


def _detect_git_info(repo_root):
    if not repo_root or not (repo_root / ".git").exists():
        return {"tag": None, "commit": None}
    tag = None
    commit = None
    try:
        res = subprocess.run(
            ["git", "describe", "--tags", "--exact-match"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode == 0 and res.stdout.strip():
            tag = res.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode == 0 and res.stdout.strip():
            commit = res.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"tag": tag, "commit": commit}


def _resolve_cli_executable():
    py = _python_executable()
    names = ("demovideo.exe", "demovideo") if os.name == "nt" else ("demovideo",)
    for name in names:
        candidate = py.parent / name
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("demovideo")
    if found:
        return str(Path(found).resolve())
    return f"{py} -m demovideo_maker"


def _installed_environment_info(core=None):
    py = str(_python_executable())
    cli_path = _resolve_cli_executable()
    data_dir = str(core.root) if core is not None else str((Path.home() / ".demovideo-maker").resolve())
    repo_root = _detect_repo_root()
    git_info = _detect_git_info(repo_root)
    return {
        "cli": cli_path,
        "python_fallback": f"{py} -m demovideo_maker",
        "data_dir": data_dir,
        "repo_root": str(repo_root) if repo_root else None,
        "version": __version__,
        "git_tag": git_info["tag"],
        "git_commit": git_info["commit"],
    }


def _format_installed_env_section(env_info):
    version_parts = [env_info["version"]]
    meta = []
    if env_info.get("git_tag"):
        meta.append(f"tag: `{env_info['git_tag']}`")
    if env_info.get("git_commit"):
        meta.append(f"commit: `{env_info['git_commit']}`")
    version_line = f"`{version_parts[0]}`" + (f" ({', '.join(meta)})" if meta else "")
    lines = [
        "## Installed environment (use directly in new sessions)",
        "",
        f"- **CLI**: `{env_info['cli']}`",
        f"- **Python fallback**: `{env_info['python_fallback']}`",
        f"- **Data directory (`--data-dir`)**: `{env_info['data_dir']}`",
    ]
    if env_info.get("repo_root"):
        lines.append(f"- **Repository**: `{env_info['repo_root']}`")
    lines.append(f"- **Version**: {version_line}")
    return "\n".join(lines)


def _inject_installed_env(skill_text, env_info):
    section = _format_installed_env_section(env_info)
    normalized = skill_text.replace("\r\n", "\n")
    match = re.match(r"^---\n.*?\n---\n", normalized, flags=re.DOTALL)
    if match:
        frontmatter = match.group(0)
        rest = normalized[match.end():].lstrip("\n")
        return f"{frontmatter}\n{section}\n\n{rest}"
    return f"{section}\n\n{normalized}"


def skill_source_file(ui_mode=DEFAULT_UI_MODE):
    require(ui_mode in UI_MODES, "INVALID_INPUT", f"Unknown UI mode '{ui_mode}'. Choose from: {', '.join(UI_MODES)}.")
    root = Path(__file__).parent / "agent_skill"
    return root / ("SKILL_MCP_APPS.md" if ui_mode == "mcp-apps" else "SKILL.md")


def install_skill(destination_parent, ui_mode=DEFAULT_UI_MODE, *, core=None, update=False):
    require(ui_mode in UI_MODES, "INVALID_INPUT", f"Unknown UI mode '{ui_mode}'. Choose from: {', '.join(UI_MODES)}.")
    source = Path(__file__).parent / "agent_skill"
    destination = Path(destination_parent).expanduser().resolve() / "demo-video-maker"
    existed = destination.exists()
    backup_path = None
    if existed:
        require(update, "OUTPUT_EXISTS", "Skill destination already exists; no files were overwritten.")
        backup_root = (core.root if core is not None else (Path.home() / ".demovideo-maker").resolve()) / "backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        backup_path = backup_root / f"skill-{_backup_timestamp()}"
        shutil.copytree(destination, backup_path)
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("SKILL_MCP_APPS.md"), dirs_exist_ok=existed)
    source_skill = source / ("SKILL_MCP_APPS.md" if ui_mode == "mcp-apps" else "SKILL.md")
    env_info = _installed_environment_info(core)
    rendered = _inject_installed_env(source_skill.read_text(encoding="utf-8"), env_info)
    (destination / "SKILL.md").write_text(rendered, encoding="utf-8")
    return {
        "path": str(destination / "SKILL.md"),
        "ui_mode": ui_mode,
        "updated": existed,
        "backup_path": str(backup_path) if backup_path else None,
        "environment": env_info,
    }


def default_mcp_config_path(client):
    require(client in MCP_INSTALL_CLIENTS, "INVALID_INPUT",
            f"Unknown MCP client '{client}'. Choose from: {', '.join(MCP_INSTALL_CLIENTS)}.")
    if client == "copilot":
        return (Path.home() / ".copilot" / "mcp-config.json").resolve()
    if client == "codex":
        return (Path.home() / ".codex" / "config.toml").resolve()
    if os.name == "nt":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return (Path(appdata) / "Code" / "User" / "mcp.json").resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "Code" / "User" / "mcp.json").resolve()
    return (Path.home() / ".config" / "Code" / "User" / "mcp.json").resolve()


def _upsert_codex_mcp_toml(existing_text, entry):
    section_lines = [
        "[mcp_servers.demovideo-maker]",
        f"command = {json.dumps(entry['command'], ensure_ascii=False)}",
        f"args = [{', '.join(json.dumps(arg, ensure_ascii=False) for arg in entry['args'])}]",
        "enabled = true",
    ]
    normalized = existing_text.replace("\r\n", "\n")
    lines = normalized.splitlines()
    header_re = re.compile(r"""^\s*\[\s*mcp_servers\.(?:demovideo-maker|"demovideo-maker"|'demovideo-maker')\s*\]\s*(?:#.*)?$""")
    table_re = re.compile(r"^\s*\[")

    start = None
    for idx, line in enumerate(lines):
        if header_re.match(line):
            start = idx
            break

    if start is not None:
        end = start + 1
        while end < len(lines) and not table_re.match(lines[end]):
            end += 1
        replacement = list(section_lines)
        if end < len(lines):
            replacement.append("")
        new_lines = lines[:start] + replacement + lines[end:]
    else:
        new_lines = list(lines)
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        new_lines.extend(section_lines)

    updated = "\n".join(new_lines) + "\n"
    if not normalized.strip():
        tomllib.loads(updated)
    else:
        try:
            tomllib.loads(normalized)
            orig_valid = True
        except tomllib.TOMLDecodeError:
            orig_valid = False
        if orig_valid:
            tomllib.loads(updated)
    return updated


def install_mcp_config(
    core,
    client,
    *,
    config_path=None,
    csp_local_origin=False,
    csp_resource_domains=None,
    csp_connect_domains=None,
):
    require(client in MCP_INSTALL_CLIENTS, "INVALID_INPUT",
            f"Unknown MCP client '{client}'. Choose from: {', '.join(MCP_INSTALL_CLIENTS)}.")
    target = Path(config_path).expanduser().resolve() if config_path else default_mcp_config_path(client)
    target.parent.mkdir(parents=True, exist_ok=True)

    backup_path = None
    if target.is_file():
        backup_root = core.root / "backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        backup_path = backup_root / f"mcp-{client}-{_backup_timestamp()}{target.suffix}"
        shutil.copy2(target, backup_path)

    base = mcp_server_config(
        core,
        csp_local_origin=csp_local_origin,
        csp_resource_domains=csp_resource_domains,
        csp_connect_domains=csp_connect_domains,
    )

    if client in ("copilot", "vscode"):
        data = {}
        if target.is_file():
            raw = target.read_text(encoding="utf-8")
            if raw.strip():
                try:
                    data = json.loads(raw)
                except ValueError as exc:
                    raise DomainError("INVALID_CONFIG", f"Existing JSON config at {target} is malformed: {exc}") from exc
                require(isinstance(data, dict), "INVALID_CONFIG", f"Existing JSON config at {target} must be an object.")
        if client == "copilot":
            entry = {"type": "local", "command": base["command"], "args": base["args"], "tools": ["*"]}
            container_key = "mcpServers"
        else:
            entry = {"type": "stdio", "command": base["command"], "args": base["args"]}
            container_key = "servers"
        servers = data.setdefault(container_key, {})
        require(isinstance(servers, dict), "INVALID_CONFIG", f"'{container_key}' in {target} must be a JSON object.")
        servers["demovideo-maker"] = entry
        content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    else:
        entry = {"command": base["command"], "args": base["args"], "enabled": True}
        existing_text = target.read_text(encoding="utf-8") if target.is_file() else ""
        content = _upsert_codex_mcp_toml(existing_text, entry)

    tmp = target.with_name(target.name + ".pending")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)

    record = {
        "command": base["command"],
        "args": list(base["args"]),
        "client": client,
        "config_path": str(target),
    }
    ui_data = _read_ui_data(core)
    if ui_data.get("mode") not in UI_MODES:
        ui_data["mode"] = DEFAULT_UI_MODE
    installed_clients = ui_data.get("installed_clients")
    if not isinstance(installed_clients, dict):
        installed_clients = {}
    installed_clients[client] = record
    ui_data["installed_clients"] = installed_clients
    ui_data["mcp_server"] = record
    _write_ui_data(core, ui_data)

    return {
        "name": "demovideo-maker",
        "client": client,
        "config_path": str(target),
        "backup_path": str(backup_path) if backup_path else None,
        "server": entry,
    }


def _load_registered_mcp_entry(client=None, config_path=None):
    if client is not None:
        require(client in MCP_INSTALL_CLIENTS, "INVALID_INPUT",
                f"Unknown MCP client '{client}'. Choose from: {', '.join(MCP_INSTALL_CLIENTS)}.")
    target = Path(config_path).expanduser().resolve() if config_path else default_mcp_config_path(client)
    if not target.is_file():
        raise DomainError("MCP_CHECK_FAILED", f"MCP config file not found: {target}", {"config_path": str(target)})
    raw = target.read_text(encoding="utf-8")
    is_toml = client == "codex" or (client is None and target.suffix.lower() == ".toml")
    if is_toml:
        try:
            data = tomllib.loads(raw)
        except tomllib.TOMLDecodeError as exc:
            raise DomainError("MCP_CHECK_FAILED", f"Failed to parse TOML config {target}: {exc}",
                              {"config_path": str(target)}) from exc
        servers = data.get("mcp_servers")
        entry = servers.get("demovideo-maker") if isinstance(servers, dict) else None
    else:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise DomainError("MCP_CHECK_FAILED", f"Failed to parse JSON config {target}: {exc}",
                              {"config_path": str(target)}) from exc
        if not isinstance(data, dict):
            raise DomainError("MCP_CHECK_FAILED", f"MCP config {target} must be a JSON object.",
                              {"config_path": str(target)})
        if client == "copilot":
            entry = (data.get("mcpServers") or {}).get("demovideo-maker") if isinstance(data.get("mcpServers"), dict) else None
        elif client == "vscode":
            entry = (data.get("servers") or {}).get("demovideo-maker") if isinstance(data.get("servers"), dict) else None
        else:
            entry = None
            for key in ("mcpServers", "servers"):
                container = data.get(key)
                if isinstance(container, dict) and "demovideo-maker" in container:
                    entry = container["demovideo-maker"]
                    break
    if not isinstance(entry, dict) or not entry.get("command") or not isinstance(entry.get("args"), list):
        raise DomainError("MCP_CHECK_FAILED", f"No valid 'demovideo-maker' MCP entry found in {target}.",
                          {"config_path": str(target)})
    return str(entry["command"]), [str(x) for x in entry["args"]], str(target)


def check_mcp_server(core, *, client=None, config_path=None, timeout=15.0):
    from .mcp_server import UI_RESOURCE_URI

    if client is not None or config_path is not None:
        command, args, resolved_config_path = _load_registered_mcp_entry(client=client, config_path=config_path)
    else:
        recorded = _read_ui_data(core).get("mcp_server")
        if isinstance(recorded, dict) and recorded.get("command") and isinstance(recorded.get("args"), list):
            command = str(recorded["command"])
            args = [str(x) for x in recorded["args"]]
            resolved_config_path = recorded.get("config_path")
        else:
            base = mcp_server_config(core)
            command, args, resolved_config_path = base["command"], list(base["args"]), None

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "demovideo-mcp-check", "version": __version__},
            },
        },
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": UI_RESOURCE_URI}},
    ]
    payload = "\n".join(json.dumps(req, ensure_ascii=False) for req in requests) + "\n"

    def _fail(message, stderr_text=""):
        tail = "\n".join((stderr_text or "").splitlines()[-20:])
        raise DomainError("MCP_CHECK_FAILED", message, {
            "command": command,
            "args": args,
            "config_path": resolved_config_path,
            "stderr_tail": tail,
        })

    try:
        proc = subprocess.Popen(
            [command, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=os.environ.copy(),
        )
    except OSError as exc:
        _fail(f"Failed to start MCP server process: {exc}")

    try:
        stdout_text, stderr_text = proc.communicate(input=payload, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        out_after, err_after = proc.communicate()
        stderr_combined = (exc.stderr or "") + (err_after or "")
        _fail(f"MCP server handshake timed out after {timeout}s.", stderr_combined)

    by_id = {}
    for line in (stdout_text or "").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
        except ValueError as exc:
            _fail(f"MCP server emitted non-JSON output on stdout: {exc}", stderr_text)
        if isinstance(msg, dict) and "id" in msg:
            by_id[msg["id"]] = msg

    for req_id, label in ((1, "initialize"), (2, "tools/list"), (3, "resources/read")):
        resp = by_id.get(req_id)
        if not isinstance(resp, dict):
            _fail(f"MCP server did not respond to '{label}' (exit_code={proc.returncode}).", stderr_text)
        if "error" in resp:
            _fail(f"MCP server returned error for '{label}': {resp['error']}", stderr_text)
        if "result" not in resp or not isinstance(resp["result"], dict):
            _fail(f"MCP server returned invalid result for '{label}'.", stderr_text)

    server_info = by_id[1]["result"].get("serverInfo")
    if not isinstance(server_info, dict):
        _fail("MCP initialize response missing serverInfo.", stderr_text)
    tools = by_id[2]["result"].get("tools")
    if not isinstance(tools, list) or not tools:
        _fail("MCP tools/list returned no tools.", stderr_text)
    contents = by_id[3]["result"].get("contents")
    if not isinstance(contents, list) or not contents or not isinstance(contents[0], dict):
        _fail("MCP resources/read returned empty contents.", stderr_text)
    html = contents[0].get("text")
    ui_meta = (contents[0].get("_meta") or {}).get("ui") if isinstance(contents[0].get("_meta"), dict) else None
    if not isinstance(html, str) or not html.strip():
        _fail("MCP resources/read returned empty workbench HTML.", stderr_text)
    if not isinstance(ui_meta, dict):
        _fail("MCP resources/read response missing _meta.ui.", stderr_text)

    return {
        "ok": True,
        "command": command,
        "args": args,
        "config_path": resolved_config_path,
        "server_info": server_info,
        "tool_count": len(tools),
        "ui_resource_ok": True,
        "ui_meta": ui_meta,
    }
