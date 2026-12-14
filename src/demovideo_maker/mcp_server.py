"""Standalone stdio MCP Apps server backed directly by DemoVideoMaker Core.

Zero third-party Python dependencies. Implements JSON-RPC 2.0 over stdio
supporting MCP Apps UI resources (text/html;profile=mcp-app) and tools.
"""

import base64
from datetime import datetime, timezone
import json
import mimetypes
from pathlib import Path
import re
import sys
import time

from . import __version__, product_browser
from .chapters import video_chapters
from .core import Core, dumps
from .errors import DomainError, require
from .hosts import format_continuation_message
from .preferences import get_preferences, update_preferences
from .ui_config import normalize_csp_domains
from .workbench import ensure_local_origin, ensure_local_preview, export_and_reveal_video

UI_RESOURCE_URI = "ui://demovideo-maker/workbench.html"
UI_MIME_TYPE = "text/html;profile=mcp-app"
DEFAULT_CHUNK_SIZE = 128 * 1024
MAX_CHUNK_SIZE = 2 * 1024 * 1024
VIEW_TTL_SECONDS = 300.0
VALID_DISPLAY_MODES = ("inline", "fullscreen", "pip")
SAFE_MEDIA_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_LOCAL_ORIGIN_RE = re.compile(r"^http://(?:127\.0\.0\.1|localhost):(\d+)$")


def _valid_local_origin(origin):
    if not isinstance(origin, str):
        return None
    candidate = origin.strip()
    match = _LOCAL_ORIGIN_RE.match(candidate)
    if not match:
        return None
    port = int(match.group(1))
    return candidate if 1 <= port <= 65535 else None


def build_workbench_html():
    """Assemble a self-contained single HTML document for the MCP Apps UI."""
    pkg = Path(__file__).parent
    base_css = (pkg / "web" / "style.css").read_text(encoding="utf-8")
    mcp_css = (pkg / "mcp_ui" / "style.css").read_text(encoding="utf-8")
    mcp_js = (pkg / "mcp_ui" / "app.js").read_text(encoding="utf-8")
    # Prevent premature script tag termination if literal </script> ever appears.
    safe_js = mcp_js.replace("</script>", "<\\/script>")
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width,initial-scale=1">\n'
        "  <title>DemoVideoMaker · MCP Apps 工作台</title>\n"
        "  <style>\n"
        f"{base_css}\n"
        f"{mcp_css}\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        '  <header class="topbar">'
        '<span class="brand"><span class="mark">D</span> DemoVideoMaker</span>'
        '<span id="collapsed-summary" class="collapsed-summary" hidden></span>'
        '<span id="connection" role="status">初始化中…</span>'
        '<select id="theme" aria-label="主题">'
        '<option value="auto">Style</option>'
        '<option value="light">Light</option>'
        '<option value="dark">Dark</option>'
        "</select>"
        '<button id="display-mode" type="button" class="small quiet" title="在侧边栏中打开完整工作台">在侧边栏查看</button>'
        '<button id="toggle-collapse" type="button" class="small quiet" title="折叠或展开卡片">折叠卡片</button>'
        "</header>\n"
        '  <div id="notice" role="status" hidden></div>\n'
        '  <main id="app"><p class="empty">正在读取持久化项目…</p></main>\n'
        '  <footer class="site-footer">你的 Agent 负责创作 · 你掌握每一步决定 · 状态保存在本机</footer>\n'
        "  <script>\n"
        f"{safe_js}\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def _continuation_message(core, project_id, stage_id, revision, kind="confirm"):
    return format_continuation_message(project_id, stage_id, kind)


def _project_payload(core, project_id):
    project = core.project(project_id)
    project["video_chapters"] = video_chapters(core, project)
    return project


def _tool_definitions():
    return [
        {
            "name": "dvm_open_workbench",
            "description": (
                "Open the interactive 4-step DemoVideoMaker MCP Apps workbench UI "
                "(产品分析 → 故事大纲 → 分镜与素材 → 视频制作) for a project. "
                "Omit display_mode by default so the server follows the user's saved "
                "preferred_display_mode preference (auto-expanding the side panel once "
                "on first use or when fullscreen is preferred)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "DemoVideoMaker project ID (e.g. p_...). Optional; defaults to the latest project."},
                    "stage": {"type": "string", "description": "Optional stage ID to focus (product_analysis, story_design, shot_script, material_preparation, video_production)."},
                    "theme": {"type": "string", "enum": ["auto", "light", "dark"], "default": "auto"},
                    "display_mode": {
                        "type": "string",
                        "enum": ["inline", "fullscreen"],
                        "default": "fullscreen",
                        "description": "Omit by default so user preferences decide automatically; pass only when the user explicitly requests a one-off inline or fullscreen override.",
                    },
                },
            },
            "_meta": {
                "ui": {"resourceUri": UI_RESOURCE_URI},
                "ui/resourceUri": UI_RESOURCE_URI,
            },
        },
        {
            "name": "dvm_workbench_status",
            "description": (
                "Check whether a project's workbench card is currently open in the side panel (fullscreen) "
                "without rendering a new UI card. If open in the side panel, optionally notifies it to focus a target stage."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "DemoVideoMaker project ID."},
                    "stage": {"type": "string", "description": "Optional stage ID to focus in an already-open workbench."},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "dvm_list_projects",
            "description": "List DemoVideoMaker projects in the persistent data directory.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "dvm_get_project",
            "description": "Read the full authoritative state of a DemoVideoMaker project, including stages, assets, and video chapters.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "view_id": {"type": "string", "description": "Optional unique UI view instance ID for active-view heartbeat tracking."},
                    "display_mode": {"type": "string", "enum": ["inline", "fullscreen", "pip"], "description": "Optional current display mode of the calling UI view."},
                    "claim_auto_fullscreen": {"type": "boolean", "description": "Optional. Atomically claim the one-time automatic fullscreen expansion for this project."},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "dvm_save_stage",
            "description": "Save draft edits for a stage without confirming it.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "stage": {"type": "string"},
                    "base_revision": {"type": "string"},
                    "content": {"type": "object"},
                },
                "required": ["project_id", "stage", "base_revision", "content"],
            },
        },
        {
            "name": "dvm_confirm_stage",
            "description": "Save (if modified) and confirm a stage revision. Returns next workflow action and continuation message.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "stage": {"type": "string"},
                    "revision": {"type": "string"},
                    "content": {"type": "object"},
                    "request_id": {"type": "string"},
                    "display_mode": {"type": "string", "enum": ["inline", "fullscreen"]},
                },
                "required": ["project_id", "stage", "revision"],
            },
        },
        {
            "name": "dvm_request_change",
            "description": "Submit a scoped change request on the final video (scope: video, scene, shots, story).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "revision": {"type": "string"},
                    "feedback": {"type": "string"},
                    "scope": {"type": "string", "enum": ["video", "scene", "shots", "story"], "default": "video"},
                    "scene_id": {"type": ["string", "null"]},
                    "request_id": {"type": "string"},
                    "display_mode": {"type": "string", "enum": ["inline", "fullscreen"]},
                },
                "required": ["project_id", "revision", "feedback", "request_id"],
            },
        },
        {
            "name": "dvm_update_settings",
            "description": (
                "Update project brief (same review mode only). Changing a project's review mode "
                "directly is rejected; use dvm_choose_review_mode with project_id and target_mode "
                "so the user confirms via the inline card."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "base_version": {"type": "integer"},
                    "brief": {"type": "string"},
                    "mode": {"type": "string", "enum": ["interactive", "automatic"]},
                },
                "required": ["project_id", "base_version", "brief", "mode"],
            },
        },
        {
            "name": "dvm_control_project",
            "description": "Pause, resume, or cancel a project.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["pause", "resume", "cancel"]},
                },
                "required": ["project_id", "action"],
            },
        },
        {
            "name": "dvm_read_asset_chunk",
            "description": "Read a base64-encoded binary chunk of a registered project media asset for inline MCP preview.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "asset_id": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "length": {"type": "integer", "minimum": 1, "maximum": MAX_CHUNK_SIZE, "default": DEFAULT_CHUNK_SIZE},
                },
                "required": ["project_id", "asset_id"],
            },
        },
        {
            "name": "dvm_choose_review_mode",
            "description": (
                "Open a lightweight inline MCP Apps card. Without project_id: asks the user to choose "
                "their global default workflow mode (interactive vs automatic) on first-time use. "
                "With project_id and target_mode: opens a project-scoped confirmation card to switch "
                "ONLY that project's mode (leaving global preferences unchanged) when the user explicitly "
                "requested a mode different from their saved preference or current project mode."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "Optional project ID to request a project-scoped mode switch (does not modify global preferences)."},
                    "target_mode": {"type": "string", "enum": ["interactive", "automatic"], "description": "Target mode for the project-scoped switch card (required when project_id is provided)."},
                    "reason": {"type": "string", "description": "Optional concise explanation of why switching this project's mode is being proposed."},
                    "project_name": {"type": "string", "description": "Optional project or product name for context."},
                    "source": {"type": "string", "description": "Optional product URL or path for context."},
                    "brief": {"type": "string", "description": "Optional brief summary for context."},
                    "theme": {"type": "string", "enum": ["auto", "light", "dark"], "default": "auto"},
                },
            },
            "_meta": {
                "ui": {"resourceUri": UI_RESOURCE_URI},
                "ui/resourceUri": UI_RESOURCE_URI,
            },
        },
        {
            "name": "dvm_confirm_project_mode_change",
            "description": (
                "App-only confirmation tool invoked when the user clicks Switch or Keep on the inline project "
                "mode confirmation card. Consumes the single-use request; switching changes ONLY the specified "
                "project's mode (never global preferences) and validates project_id, request_id, target_mode, and base_version."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "request_id": {"type": "string"},
                    "target_mode": {"type": "string", "enum": ["interactive", "automatic"]},
                    "base_version": {"type": "integer"},
                    "decision": {"type": "string", "enum": ["switch", "keep"], "default": "switch"},
                },
                "required": ["project_id", "request_id", "target_mode", "base_version"],
            },
            "_meta": {
                "ui": {
                    "resourceUri": UI_RESOURCE_URI,
                    "visibility": ["app"],
                },
                "ui/resourceUri": UI_RESOURCE_URI,
            },
        },
        {
            "name": "dvm_set_preferences",
            "description": "Persist global DemoVideoMaker user preferences (default_mode and/or preferred_display_mode).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "default_mode": {"type": "string", "enum": ["interactive", "automatic"]},
                    "preferred_display_mode": {"type": "string", "enum": ["fullscreen", "inline"]},
                },
            },
        },
        {
            "name": "dvm_open_login_gate",
            "description": (
                "Open a lightweight inline MCP Apps card guiding the user to log in inside the visible "
                "product browser window and click '已完成登录，继续' or '不需要登录，直接继续'."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "DemoVideoMaker project ID."},
                    "url": {"type": "string", "description": "Optional product URL to display."},
                    "browser": {"type": "string", "description": "Optional browser channel name (chromium, msedge, chrome)."},
                    "reason": {"type": "string", "description": "Optional explanation of why login is needed."},
                    "theme": {"type": "string", "enum": ["auto", "light", "dark"], "default": "auto"},
                },
                "required": ["project_id"],
            },
            "_meta": {
                "ui": {"resourceUri": UI_RESOURCE_URI},
                "ui/resourceUri": UI_RESOURCE_URI,
            },
        },
        {
            "name": "dvm_ensure_local_preview",
            "description": "Ensure the local loopback Web service is running for video Range streaming (scene clips and final video) and return a local preview URL.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "asset_id": {"type": "string"},
                    "stage": {"type": "string", "default": "video_production"},
                    "theme": {"type": "string", "enum": ["auto", "light", "dark"], "default": "auto"},
                    "start_server": {"type": "boolean", "default": True},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "dvm_export_video",
            "description": "Export the project's demo video to a human-readable filename under the project's exports/ folder and reveal it in the OS file manager.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "DemoVideoMaker project ID."},
                    "asset_id": {"type": "string", "description": "Optional video asset ID; defaults to the current video_production deliverable."},
                },
                "required": ["project_id"],
            },
        },
    ]


class MCPServer:
    def __init__(
        self,
        core,
        *,
        local_preview_fn=None,
        local_origin_fn=None,
        export_video_fn=None,
        clock=None,
        view_ttl=VIEW_TTL_SECONDS,
        csp_local_origin=False,
        csp_resource_domains=None,
        csp_connect_domains=None,
    ):
        self.core = core
        self._local_preview = local_preview_fn or ensure_local_preview
        self._local_origin = local_origin_fn or ensure_local_origin
        self._export_video = export_video_fn or export_and_reveal_video
        self._clock = clock or time.monotonic
        self._view_ttl = float(view_ttl)
        self._csp_local_origin = bool(csp_local_origin)
        self._csp_resource_domains = normalize_csp_domains(csp_resource_domains)
        self._csp_connect_domains = normalize_csp_domains(csp_connect_domains)
        self._active_views = {}
        self._focus_state = {}

    def _ui_csp(self):
        resource_domains = []
        connect_domains = []
        if self._csp_local_origin:
            origin = None
            try:
                origin = _valid_local_origin(self._local_origin(self.core))
            except Exception:
                origin = None
            if origin:
                resource_domains.append(origin)
                connect_domains.append(origin)
        resource_domains = normalize_csp_domains([*resource_domains, *self._csp_resource_domains])
        connect_domains = normalize_csp_domains([*connect_domains, *self._csp_connect_domains])
        csp = {}
        if resource_domains:
            csp["resourceDomains"] = resource_domains
        if connect_domains:
            csp["connectDomains"] = connect_domains
        return csp or None

    def _prune_views(self, project_id=None):
        now = self._clock()
        pids = [project_id] if project_id is not None else list(self._active_views.keys())
        for pid in pids:
            views = self._active_views.get(pid)
            if not views:
                continue
            expired = [vid for vid, info in views.items() if now - info["last_seen"] > self._view_ttl]
            for vid in expired:
                del views[vid]
            if not views:
                self._active_views.pop(pid, None)

    def _record_view(self, project_id, view_id, display_mode):
        if not view_id:
            return
        mode = display_mode or "inline"
        require(mode in VALID_DISPLAY_MODES, "INVALID_INPUT", f"Unknown display_mode: {mode}")
        self._prune_views(project_id)
        vid = str(view_id)
        if mode == "fullscreen":
            views = self._active_views.setdefault(project_id, {})
            views[vid] = {"display_mode": mode, "last_seen": self._clock()}
        else:
            views = self._active_views.get(project_id)
            if views and vid in views:
                del views[vid]
                if not views:
                    self._active_views.pop(project_id, None)

    def _get_focus(self, project_id):
        return self._focus_state.get(project_id) or {"focus_stage": None, "focus_seq": 0}

    def _auto_fullscreen_marker(self, project_id):
        return self.core.root / "projects" / project_id / "mcp_auto_fullscreen.json"

    def _has_auto_fullscreen_claimed(self, project_id):
        if not project_id:
            return False
        return self._auto_fullscreen_marker(project_id).exists()

    def _claim_auto_fullscreen(self, project_id):
        marker = self._auto_fullscreen_marker(project_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("x", encoding="utf-8") as fh:
                fh.write(json.dumps({"claimed_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False))
            return True
        except FileExistsError:
            return False

    def handle_request(self, message):
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request")
        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}
        # Notifications have no id and expect no response.
        if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
            return None
        try:
            if method == "initialize":
                client_version = params.get("protocolVersion") or "2025-03-26"
                return self._result(req_id, {
                    "protocolVersion": client_version,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"listChanged": False},
                    },
                    "serverInfo": {"name": "demovideo-maker", "version": __version__},
                })
            if method == "ping":
                return self._result(req_id, {})
            if method == "tools/list":
                return self._result(req_id, {"tools": _tool_definitions()})
            if method == "resources/list":
                return self._result(req_id, {
                    "resources": [
                        {
                            "uri": UI_RESOURCE_URI,
                            "name": "DemoVideoMaker Workbench",
                            "description": "Interactive 4-step DemoVideoMaker MCP Apps workbench UI.",
                            "mimeType": UI_MIME_TYPE,
                        }
                    ]
                })
            if method == "resources/read":
                uri = params.get("uri")
                require(uri == UI_RESOURCE_URI, "NOT_FOUND", f"Unknown resource URI: {uri}")
                ui_meta = {"prefersBorder": True}
                csp = self._ui_csp()
                if csp:
                    ui_meta["csp"] = csp
                return self._result(req_id, {
                    "contents": [
                        {
                            "uri": UI_RESOURCE_URI,
                            "mimeType": UI_MIME_TYPE,
                            "text": build_workbench_html(),
                            "_meta": {
                                "ui": ui_meta,
                                "openai/widgetMinFrameHeight": 45,
                            },
                        }
                    ]
                })
            if method == "tools/call":
                name = params.get("name")
                arguments = params.get("arguments") or {}
                return self._result(req_id, self._call_tool(name, arguments))
            return self._error(req_id, -32601, f"Method not found: {method}")
        except DomainError as exc:
            if method == "tools/call":
                return self._tool_error(req_id, exc.code, str(exc))
            return self._error(req_id, -32602, f"{exc.code}: {exc}")
        except (ValueError, KeyError, TypeError) as exc:
            if method == "tools/call":
                return self._tool_error(req_id, "INVALID_INPUT", str(exc))
            return self._error(req_id, -32602, str(exc))
        except Exception as exc:
            if method == "tools/call":
                return self._tool_error(req_id, "INTERNAL_ERROR", str(exc))
            return self._error(req_id, -32603, str(exc))

    def _call_tool(self, name, args):
        if name == "dvm_open_workbench":
            project_id = args.get("project_id")
            stage = args.get("stage")
            theme = args.get("theme") or "auto"
            display_mode = args.get("display_mode") or "fullscreen"
            require(theme in ("auto", "light", "dark"), "INVALID_INPUT", "Unknown theme.")
            require(display_mode in ("inline", "fullscreen"), "INVALID_INPUT", "Unknown display_mode.")
            allow_auto_fs = get_preferences(self.core)["preferred_display_mode"] in (None, "fullscreen")
            if project_id:
                project = _project_payload(self.core, project_id)
                if stage:
                    from .stages import stage_def
                    stage_def(stage, project["workflow_version"])
                focus = self._get_focus(project["id"])
                payload = {
                    "project": project,
                    "stage": stage,
                    "theme": theme,
                    "display_mode": display_mode,
                    "auto_fullscreen": (
                        display_mode == "fullscreen"
                        and allow_auto_fs
                        and not self._has_auto_fullscreen_claimed(project["id"])
                    ),
                    "focus_seq": focus["focus_seq"],
                    "projects": self.core.list_projects(),
                }
                summary = f"Opened DemoVideoMaker workbench for {project['name']} ({project['id']})."
            else:
                projects = self.core.list_projects()
                if projects:
                    project = _project_payload(self.core, projects[0]["id"])
                    focus = self._get_focus(project["id"])
                    payload = {
                        "project": project,
                        "stage": stage,
                        "theme": theme,
                        "display_mode": display_mode,
                        "auto_fullscreen": (
                            display_mode == "fullscreen"
                            and allow_auto_fs
                            and not self._has_auto_fullscreen_claimed(project["id"])
                        ),
                        "focus_seq": focus["focus_seq"],
                        "projects": projects,
                    }
                    summary = f"Opened DemoVideoMaker workbench for latest project {project['name']} ({project['id']})."
                else:
                    payload = {
                        "project": None,
                        "stage": stage,
                        "theme": theme,
                        "display_mode": display_mode,
                        "auto_fullscreen": False,
                        "focus_seq": 0,
                        "projects": [],
                    }
                    summary = "Opened DemoVideoMaker workbench (no projects yet)."
            return self._tool_ok(payload, summary)

        if name == "dvm_workbench_status":
            project_id = args["project_id"]
            stage = args.get("stage")
            project = self.core.project(project_id)
            if stage:
                from .stages import stage_def
                stage_def(stage, project["workflow_version"])
            self._prune_views(project_id)
            views = self._active_views.get(project_id, {})
            side_panel_views = [v for v in views.values() if v.get("display_mode") == "fullscreen"]
            in_side_panel = len(side_panel_views) > 0
            focus = self._focus_state.setdefault(project_id, {"focus_stage": None, "focus_seq": 0})
            if in_side_panel and stage:
                focus["focus_stage"] = stage
                focus["focus_seq"] += 1
            payload = {
                "project_id": project_id,
                "already_open": in_side_panel,
                "already_open_in_side_panel": in_side_panel,
                "in_side_panel": in_side_panel,
                "active_side_panel_views": len(side_panel_views),
                "active_views": len(views),
                "focus_stage": focus["focus_stage"],
                "focus_seq": focus["focus_seq"],
                "hint": (
                    "Workbench is already open in the side panel and will update to the target stage automatically. Do not call dvm_open_workbench again."
                    if in_side_panel
                    else "No open side-panel workbench found. Call dvm_open_workbench to open a new inline card."
                ),
            }
            summary = (
                f"Workbench already open in side panel ({len(side_panel_views)} active view(s))."
                if in_side_panel
                else "No open side-panel workbench."
            )
            return self._tool_ok(payload, summary)

        if name == "dvm_list_projects":
            projects = self.core.list_projects()
            return self._tool_ok({"projects": projects}, f"Found {len(projects)} project(s).")

        if name == "dvm_get_project":
            project_id = args["project_id"]
            if args.get("view_id"):
                self._record_view(project_id, args["view_id"], args.get("display_mode"))
            project = _project_payload(self.core, project_id)
            allow_auto_fs = get_preferences(self.core)["preferred_display_mode"] in (None, "fullscreen")
            auto_fullscreen_granted = (
                bool(self._claim_auto_fullscreen(project_id))
                if args.get("claim_auto_fullscreen") and allow_auto_fs
                else False
            )
            focus = self._get_focus(project_id)
            return self._tool_ok(
                {
                    "project": project,
                    "focus_stage": focus["focus_stage"],
                    "focus_seq": focus["focus_seq"],
                    "auto_fullscreen_granted": auto_fullscreen_granted,
                },
                f"Loaded project {project['id']}.",
            )

        if name == "dvm_save_stage":
            result = self.core.edit(
                args["project_id"],
                args["stage"],
                args["base_revision"],
                args["content"],
                author="workbench_user",
            )
            return self._tool_ok(result, f"Saved draft revision {result['revision']}.")

        if name == "dvm_confirm_stage":
            project_id = args["project_id"]
            stage_id = args["stage"]
            display_mode = args.get("display_mode")
            if display_mode is not None:
                require(display_mode in ("inline", "fullscreen"), "INVALID_INPUT", f"Unknown display_mode: {display_mode}")
            result = self.core.confirm(
                project_id,
                stage_id,
                args["revision"],
                args.get("content"),
                continue_in_host=False,
                request_id=args.get("request_id"),
            )
            if display_mode in ("inline", "fullscreen"):
                update_preferences(self.core, preferred_display_mode=display_mode)
            next_info = result.get("next") or self.core.next_action(project_id)
            project = self.core.project(project_id)
            continuation_message = None
            if project["control"] == "running" and next_info.get("next_action") == "execute":
                continuation_message = _continuation_message(self.core, project_id, stage_id, result["revision"], "confirm")
            payload = {**result, "continuation_message": continuation_message}
            return self._tool_ok(payload, f"Confirmed stage {stage_id} revision {result['revision']}.")

        if name == "dvm_request_change":
            project_id = args["project_id"]
            scope = args.get("scope") or "video"
            display_mode = args.get("display_mode")
            if display_mode is not None:
                require(display_mode in ("inline", "fullscreen"), "INVALID_INPUT", f"Unknown display_mode: {display_mode}")
            result = self.core.request_change(
                project_id,
                args["revision"],
                args["feedback"],
                scope=scope,
                scene_id=args.get("scene_id"),
                request_id=args["request_id"],
                continue_in_host=False,
            )
            if display_mode in ("inline", "fullscreen"):
                update_preferences(self.core, preferred_display_mode=display_mode)
            target = {"video": "video_production", "scene": "shot_script", "shots": "shot_script", "story": "story_design"}[scope]
            continuation_message = _continuation_message(self.core, project_id, target, result["revision"], "change")
            payload = {**result, "continuation_message": continuation_message}
            return self._tool_ok(payload, f"Submitted scoped change request ({scope}).")

        if name == "dvm_update_settings":
            result = self.core.update_project(
                args["project_id"],
                int(args["base_version"]),
                args["brief"],
                args["mode"],
            )
            return self._tool_ok(result, "Updated project settings.")

        if name == "dvm_control_project":
            result = self.core.control(args["project_id"], args["action"])
            return self._tool_ok(result, f"Updated project control: {args['action']}.")

        if name == "dvm_read_asset_chunk":
            return self._tool_ok(self._read_asset_chunk(args), "Read asset chunk.")

        if name == "dvm_choose_review_mode":
            theme = args.get("theme") or "auto"
            require(theme in ("auto", "light", "dark"), "INVALID_INPUT", "Unknown theme.")
            project_id = args.get("project_id")
            if project_id:
                target_mode = args.get("target_mode")
                require(target_mode in ("interactive", "automatic"), "INVALID_INPUT",
                        "target_mode ('interactive' or 'automatic') is required when project_id is provided.")
                req = self.core.request_project_mode_change(project_id, target_mode, reason=args.get("reason") or "")
                payload = {
                    "view_kind": "choose_mode",
                    "scope": "project",
                    "project_id": req["project_id"],
                    "project_name": req["project_name"],
                    "current_mode": req["from_mode"],
                    "target_mode": req["target_mode"],
                    "base_version": req["base_version"],
                    "request_id": req["request_id"],
                    "reason": req["reason"],
                    "theme": theme,
                    "auto_fullscreen": False,
                }
                return self._tool_ok(payload, f"Opened project mode switch confirmation card for {req['project_id']}.")
            prefs = get_preferences(self.core)
            payload = {
                "view_kind": "choose_mode",
                "scope": "global",
                "preferences": prefs,
                "context": {
                    "project_name": args.get("project_name") or "",
                    "source": args.get("source") or "",
                    "brief": args.get("brief") or "",
                },
                "theme": theme,
                "auto_fullscreen": False,
            }
            return self._tool_ok(payload, "Opened review mode selection card.")

        if name == "dvm_confirm_project_mode_change":
            decision = args.get("decision", "switch")
            result = self.core.confirm_project_mode_change(
                args["project_id"],
                args["request_id"],
                args["target_mode"],
                int(args["base_version"]),
                decision=decision,
            )
            mode_label = "一键成片" if result["mode"] == "automatic" else "逐步骤审阅"
            if decision == "keep":
                if result["next"].get("next_action") == "review":
                    continuation_message = (
                        f"已确认保持当前项目（{result['project_id']}）的「{mode_label}」模式"
                        "（全局偏好不变；当前已有待审阶段仍需你确认）。"
                    )
                else:
                    continuation_message = (
                        f"已确认保持当前项目（{result['project_id']}）的「{mode_label}」模式"
                        "（全局偏好不变），请继续。"
                    )
                return self._tool_ok(
                    {**result, "continuation_message": continuation_message},
                    f"Kept project {result['project_id']} mode as {result['mode']}.",
                )
            if result["next"].get("next_action") == "review":
                continuation_message = (
                    f"已确认将当前项目（{result['project_id']}）切换为「{mode_label}」模式"
                    "（仅影响本项目，全局偏好不变；当前已有待审阶段仍需你确认）。"
                )
            else:
                continuation_message = (
                    f"已确认将当前项目（{result['project_id']}）切换为「{mode_label}」模式"
                    "（仅影响本项目，全局偏好不变），请继续。"
                )
            return self._tool_ok(
                {**result, "continuation_message": continuation_message},
                f"Switched project {result['project_id']} mode to {result['mode']}.",
            )

        if name == "dvm_set_preferences":
            update_kwargs = {}
            default_mode = args.get("default_mode")
            preferred_display_mode = args.get("preferred_display_mode")
            if default_mode is not None:
                update_kwargs["default_mode"] = default_mode
            if preferred_display_mode is not None:
                update_kwargs["preferred_display_mode"] = preferred_display_mode
            prefs = update_preferences(self.core, **update_kwargs) if update_kwargs else get_preferences(self.core)
            continuation_message = None
            if default_mode == "interactive":
                continuation_message = "已选择「逐步骤审阅」作为默认制作方式，请继续。"
            elif default_mode == "automatic":
                continuation_message = "已选择「一键成片」作为默认制作方式，请继续。"
            return self._tool_ok(
                {"preferences": prefs, "continuation_message": continuation_message},
                "Updated DemoVideoMaker preferences.",
            )

        if name == "dvm_open_login_gate":
            project_id = args["project_id"]
            theme = args.get("theme") or "auto"
            require(theme in ("auto", "light", "dark"), "INVALID_INPUT", "Unknown theme.")
            project = _project_payload(self.core, project_id)
            try:
                browser_info = product_browser.status(self.core, project_id)
            except Exception:
                browser_info = {}
            payload = {
                "view_kind": "login_gate",
                "project": project,
                "url": args.get("url") or project.get("source") or "",
                "browser": args.get("browser") or browser_info.get("browser") or "chromium",
                "reason": args.get("reason") or "",
                "theme": theme,
                "auto_fullscreen": False,
            }
            return self._tool_ok(payload, f"Opened login confirmation card for project {project['id']}.")

        if name == "dvm_ensure_local_preview":
            project_id = args["project_id"]
            project = self.core.project(project_id)
            asset_id = args.get("asset_id")
            if not asset_id:
                video_stage = next((s for s in project["stages"] if s["id"] == "video_production"), None)
                asset_id = (video_stage or {}).get("content", {}).get("video_asset_id") if video_stage and video_stage.get("content") else None
            info = self._local_preview(
                self.core,
                project_id,
                asset_id=asset_id,
                stage=args.get("stage") or "video_production",
                theme=args.get("theme") or "auto",
                start_server=bool(args.get("start_server", True)),
            )
            return self._tool_ok(info, "Local preview info ready.")

        if name == "dvm_export_video":
            project_id = args["project_id"]
            asset_id = args.get("asset_id")
            info = self._export_video(self.core, project_id, asset_id=asset_id)
            return self._tool_ok(info, f"Exported video to {info.get('path', '')}.")

        raise DomainError("UNKNOWN_TOOL", f"Unknown tool: {name}")

    def _read_asset_chunk(self, args):
        project_id = args["project_id"]
        asset_id = args["asset_id"]
        offset = int(args.get("offset", 0))
        length = int(args.get("length", DEFAULT_CHUNK_SIZE))
        require(offset >= 0, "INVALID_INPUT", "Chunk offset must be >= 0.")
        require(1 <= length <= MAX_CHUNK_SIZE, "INVALID_INPUT", f"Chunk length must be between 1 and {MAX_CHUNK_SIZE}.")
        asset = self.core.asset(project_id, asset_id, verify=False)
        path = Path(asset["absolute_path"])
        require(path.is_file(), "NOT_FOUND", "Asset file not found.")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        safe_media = mime.startswith(("video/", "audio/")) or mime in SAFE_MEDIA_IMAGE_TYPES
        if not safe_media:
            mime = "application/octet-stream"
        total_size = path.stat().st_size
        require(offset <= total_size, "INVALID_INPUT", "Chunk offset exceeds file size.")
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(length)
        next_offset = offset + len(data)
        return {
            "asset_id": asset_id,
            "mime_type": mime,
            "safe_media": safe_media,
            "total_size": total_size,
            "offset": offset,
            "length": len(data),
            "next_offset": next_offset,
            "done": next_offset >= total_size,
            "data_base64": base64.b64encode(data).decode("ascii"),
        }

    @staticmethod
    def _result(req_id, result):
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id, code, message):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    @staticmethod
    def _tool_ok(payload, summary):
        return {
            "content": [{"type": "text", "text": dumps(payload)}],
            "structuredContent": payload,
            "isError": False,
        }

    @staticmethod
    def _tool_error(req_id, code, message):
        payload = {"error": {"code": code, "message": message}}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": f"{code}: {message}"}],
                "structuredContent": payload,
                "isError": True,
            },
        }


def serve_stdio(
    core,
    stdin=None,
    stdout=None,
    *,
    csp_local_origin=False,
    csp_resource_domains=None,
    csp_connect_domains=None,
):
    """Run the MCP Apps server over line-delimited JSON-RPC 2.0 stdio."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    server = MCPServer(
        core,
        csp_local_origin=csp_local_origin,
        csp_resource_domains=csp_resource_domains,
        csp_connect_domains=csp_connect_domains,
    )
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as exc:
            response = server._error(None, -32700, f"Parse error: {exc}")
        else:
            response = server.handle_request(message)
        if response is not None:
            out_stream.write(dumps(response) + "\n")
            out_stream.flush()
