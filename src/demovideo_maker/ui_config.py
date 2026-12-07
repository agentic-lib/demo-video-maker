"""Independent UI interaction mode configuration (web vs mcp-apps)."""

import json
from pathlib import Path
import shutil
import sys

from .core import dumps
from .errors import require

UI_MODES = ("web", "mcp-apps")
DEFAULT_UI_MODE = "web"


def ui_config_path(core):
    return core.root / "ui.json"


def get_ui_mode(core):
    try:
        data = json.loads(ui_config_path(core).read_text(encoding="utf-8"))
        mode = data.get("mode", DEFAULT_UI_MODE)
        return mode if mode in UI_MODES else DEFAULT_UI_MODE
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_UI_MODE


def set_ui_mode(core, mode):
    require(mode in UI_MODES, "INVALID_INPUT", f"Unknown UI mode '{mode}'. Choose from: {', '.join(UI_MODES)}.")
    ui_config_path(core).write_text(dumps({"mode": mode}), encoding="utf-8")
    return ui_status(core)


def ui_status(core):
    mode = get_ui_mode(core)
    if mode == "mcp-apps":
        return {
            "mode": "mcp-apps",
            "available_modes": list(UI_MODES),
            "description": "MCP Apps inline/side-panel UI via `demovideo mcp serve`; local Web workbench remains independently available.",
            "mcp_server": mcp_server_config(core),
        }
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
        "command": str(Path(sys.executable).resolve()),
        "args": args,
    }


def skill_source_file(ui_mode=DEFAULT_UI_MODE):
    require(ui_mode in UI_MODES, "INVALID_INPUT", f"Unknown UI mode '{ui_mode}'. Choose from: {', '.join(UI_MODES)}.")
    root = Path(__file__).parent / "agent_skill"
    return root / ("SKILL_MCP_APPS.md" if ui_mode == "mcp-apps" else "SKILL.md")


def install_skill(destination_parent, ui_mode=DEFAULT_UI_MODE):
    require(ui_mode in UI_MODES, "INVALID_INPUT", f"Unknown UI mode '{ui_mode}'. Choose from: {', '.join(UI_MODES)}.")
    source = Path(__file__).parent / "agent_skill"
    destination = Path(destination_parent).expanduser().resolve() / "demo-video-maker"
    require(not destination.exists(), "OUTPUT_EXISTS", "Skill destination already exists; no files were overwritten.")
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("SKILL_MCP_APPS.md"))
    if ui_mode == "mcp-apps":
        shutil.copyfile(source / "SKILL_MCP_APPS.md", destination / "SKILL.md")
    return {"path": str(destination / "SKILL.md"), "ui_mode": ui_mode}
