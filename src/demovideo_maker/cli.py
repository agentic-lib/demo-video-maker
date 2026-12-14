import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .core import Core, dumps
from .errors import DomainError, require
from .stages import STAGES, guidance, stage_def


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise DomainError("USAGE_ERROR", message)


def load_json(path):
    return json.load(sys.stdin) if path == "-" else json.loads(Path(path).read_text(encoding="utf-8-sig"))


def parser():
    p = Parser(description="DemoVideoMaker: your agent creates; the CLI persists; the web edits. All results are JSON.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--data-dir", help="Persistent storage root (or DVM_DATA_DIR).")
    p.add_argument("--json", action="store_true", help="Accepted for clarity; JSON is always the default.")
    top = p.add_subparsers(dest="command", required=True)
    init = top.add_parser("init", help="Create storage, diagnose dependencies, optionally install selected capabilities.")
    init.add_argument("--install", nargs="+", choices=["capture", "media", "render", "tts"])
    init.add_argument("--download-chromium", action="store_true", help="Force downloading Playwright bundled Chromium even if system Edge/Chrome is available.")
    init.add_argument("--client", choices=["auto", "codex", "copilot", "manual"], default="auto")
    init.add_argument("--ui", choices=["web", "mcp-apps"], help="Preferred review UI mode (web or mcp-apps).")
    top.add_parser("doctor")
    ui = top.add_parser("ui").add_subparsers(dest="action", required=True)
    ui.add_parser("status")
    ui_setup = ui.add_parser("setup")
    ui_setup.add_argument("--mode", choices=["web", "mcp-apps"], required=True)
    prefs = top.add_parser("preferences").add_subparsers(dest="action", required=True)
    prefs.add_parser("show")
    prefs_set = prefs.add_parser("set")
    prefs_set.add_argument("--default-mode", choices=["interactive", "automatic"], default=None)
    prefs_set.add_argument("--display-mode", choices=["fullscreen", "inline"], default=None)
    prefs_set.add_argument("--clear-default-mode", action="store_true")
    prefs_set.add_argument("--clear-display-mode", action="store_true")
    clients = top.add_parser("client").add_subparsers(dest="action", required=True)
    clients.add_parser("list")
    clients.add_parser("status")
    setup_client = clients.add_parser("setup")
    setup_client.add_argument("--type", choices=["auto", "codex", "copilot", "manual"], default="auto")
    install = top.add_parser("install")
    install.add_argument("--capability", action="append", required=True, choices=["capture", "media", "render", "tts"])
    install.add_argument("--download-chromium", action="store_true", help="Force downloading Playwright bundled Chromium even if system Edge/Chrome is available.")
    skill = top.add_parser("skill")
    sk = skill.add_subparsers(dest="action", required=True)
    sp = sk.add_parser("path")
    sp.add_argument("--ui", choices=["web", "mcp-apps"], help="Select Skill variant for web or mcp-apps UI mode.")
    si = sk.add_parser("install")
    si.add_argument("--to", required=True, help="Explicit parent directory for a demo-video-maker skill folder.")
    si.add_argument("--ui", choices=["web", "mcp-apps"], help="Install Skill configured for web or mcp-apps UI mode.")
    si.add_argument("--update", action="store_true", help="Backup and update an existing demo-video-maker skill folder.")
    project = top.add_parser("project").add_subparsers(dest="action", required=True)
    create = project.add_parser("create")
    create.add_argument("--name", required=True)
    create.add_argument("--brief", required=True)
    create.add_argument("--source", default="")
    create.add_argument("--mode", choices=["interactive", "automatic"], default=None)
    create.add_argument("--request-id")
    project.add_parser("list")
    for action in ("show", "events", "control", "update", "export"):
        a = project.add_parser(action)
        a.add_argument("project_id")
        if action == "events":
            a.add_argument("--after", type=int, default=0)
        if action == "control":
            a.add_argument("--action", dest="control_action", choices=["pause", "resume", "cancel"], required=True)
        if action == "update":
            a.add_argument("--input", required=True, help="JSON: base_version, brief, mode. '-' reads stdin.")
        if action == "export":
            a.add_argument("--output", required=True)
    nxt = top.add_parser("workflow").add_subparsers(dest="action", required=True).add_parser("next")
    nxt.add_argument("project_id")
    source = top.add_parser("source").add_subparsers(dest="action", required=True).add_parser("report")
    source.add_argument("project_id")
    source.add_argument("--input", required=True, help="JSON: state (ready/login_required), browser_ref, evidence; '-' reads stdin.")
    browser = top.add_parser('browser').add_subparsers(dest='action', required=True)
    browser_open = browser.add_parser('open')
    browser_open.add_argument('project_id')
    browser_open.add_argument('--browser', choices=['chromium', 'msedge', 'chrome'], default=None,
                              help='Browser channel for this product (defaults to existing binding or chromium).')
    browser_open.add_argument('--profile-scope', choices=['origin', 'project'], default=None,
                              help='Share local login profile across projects on the same origin (default) or isolate to this project.')
    browser_open.add_argument('--fresh-profile', action='store_true',
                              help='Isolate to this project and clear any previous local login state (e.g. to switch accounts).')
    for verb in ('status', 'save', 'stop'):
        browser.add_parser(verb).add_argument('project_id')
    stages = top.add_parser("stage").add_subparsers(dest="action", required=True)
    stages.add_parser("list")
    for action in ("guide", "schema", "template"):
        a = stages.add_parser(action)
        a.add_argument("stage")
    claim = stages.add_parser("claim")
    claim.add_argument("project_id")
    claim.add_argument("stage")
    claim.add_argument("--lease-seconds", type=int, default=1800)
    submit = stages.add_parser("submit")
    submit.add_argument("execution_id")
    submit.add_argument("--input", required=True)
    for action in ("heartbeat", "fail"):
        a = stages.add_parser(action)
        a.add_argument("execution_id")
        if action == "fail":
            a.add_argument("--message", required=True)
    recovery = stages.add_parser("recover")
    recovery.add_argument("project_id")
    recovery.add_argument("stage")
    recovery.add_argument("--reason", required=True)
    for action in ("edit", "regenerate"):
        a = stages.add_parser(action)
        a.add_argument("project_id")
        a.add_argument("stage")
        a.add_argument("--base-revision", required=True)
        a.add_argument("--input" if action == "edit" else "--feedback", required=True)
    revision = top.add_parser("revision").add_subparsers(dest="action", required=True).add_parser("show")
    revision.add_argument("project_id")
    revision.add_argument("revision_id")
    assets = top.add_parser("asset").add_subparsers(dest="action", required=True)
    add = assets.add_parser("add")
    add.add_argument("project_id")
    add.add_argument("path")
    add.add_argument("--kind", required=True, choices=["video", "image", "audio", "source", "report"])
    add.add_argument("--label", default="")
    show = assets.add_parser("show")
    show.add_argument("project_id")
    show.add_argument("asset_id")
    media = top.add_parser("media").add_subparsers(dest="action", required=True).add_parser("inspect")
    media.add_argument("project_id")
    media.add_argument("asset_id")
    cap = top.add_parser("capture").add_subparsers(dest="action", required=True).add_parser("run")
    cap.add_argument("project_id")
    cap.add_argument("--script", required=True)
    cap.add_argument("--width", type=int, default=1280)
    cap.add_argument("--height", type=int, default=720)
    cap.add_argument("--timeout", type=int, default=300)
    cap.add_argument("--headed", action="store_true")
    for noun, verb in (("material", "process"), ("video", "render")):
        a = top.add_parser(noun).add_subparsers(dest="action", required=True).add_parser(verb)
        a.add_argument("project_id")
        a.add_argument("--spec", required=True)
    tts = top.add_parser("tts").add_subparsers(dest="action", required=True)
    tts_voices = tts.add_parser("voices")
    tts_voices.add_argument("--locale", help="Filter voices by locale prefix (e.g. zh-CN, en-US).")
    tts_synth = tts.add_parser("synthesize")
    tts_synth.add_argument("project_id")
    tts_synth.add_argument("--spec", required=True, help="JSON spec file, or '-' to read stdin.")
    job = top.add_parser("job").add_subparsers(dest="action", required=True).add_parser("show")
    job.add_argument("job_id")
    workbench = top.add_parser("workbench").add_subparsers(dest="action", required=True)
    wb = workbench.add_parser("open")
    wb.add_argument("project_id")
    wb.add_argument("--stage")
    wb.add_argument("--no-browser", action="store_true")
    wb.add_argument("--client", choices=["auto", "codex", "copilot", "manual"], default="auto")
    wb.add_argument("--theme", choices=["auto", "dark", "light"], default="auto", help="Host client theme, or follow browser preference.")
    wb.add_argument("--thread-id", help="Explicit target conversation; defaults to the host-provided current conversation.")
    server = workbench.add_parser("serve")
    server.add_argument("--port", type=int, default=0)
    workbench.add_parser("stop")
    mcp = top.add_parser("mcp").add_subparsers(dest="action", required=True)
    for mcp_action, mcp_help in (
        ("serve", "Run the stdio MCP Apps server backed by Core."),
        ("config", "Output MCP server registration config for the current environment."),
        ("install", "Idempotently register or update demovideo-maker in a host client's MCP config."),
    ):
        mp = mcp.add_parser(mcp_action, help=mcp_help)
        if mcp_action == "install":
            mp.add_argument("--client", required=True, choices=["codex", "copilot", "vscode"],
                            help="Target host client MCP config format.")
            mp.add_argument("--config-path", help="Explicit config file path (defaults to the client's standard user config path).")
        mp.add_argument(
            "--csp-local-origin",
            action="store_true",
            help="Include the exact local loopback workbench origin (http://127.0.0.1:<port>) in ui.csp resourceDomains and connectDomains.",
        )
        mp.add_argument(
            "--csp-resource-domains",
            action="append",
            default=[],
            help="Comma-separated or repeatable scheme/origin entries to add to ui.csp.resourceDomains (e.g. blob:,data:).",
        )
        mp.add_argument(
            "--csp-connect-domains",
            action="append",
            default=[],
            help="Comma-separated or repeatable origin entries to add to ui.csp.connectDomains.",
        )
    mcp_check = mcp.add_parser("check", help="Run a real stdio JSON-RPC handshake smoke test against the registered MCP server.")
    mcp_check.add_argument("--client", choices=["codex", "copilot", "vscode"],
                           help="Read the registered demovideo-maker entry from this client's MCP config.")
    mcp_check.add_argument("--config-path", help="Explicit client MCP config file path to check.")
    mcp_check.add_argument("--timeout", type=float, default=15.0, help="Handshake timeout in seconds (default: 15).")
    return p


def dispatch(a):
    core = Core(a.data_dir)
    cmd, action = a.command, getattr(a, "action", None)
    if cmd in ("init", "doctor", "install"):
        from .dependencies import doctor, install
        from .hosts import HostService
        from .ui_config import set_ui_mode, ui_status
        caps = getattr(a, "install", None) if cmd == "init" else getattr(a, "capability", None)
        report = install(core, caps, download_chromium=bool(getattr(a, "download_chromium", False))) if caps else doctor(core)
        hosts = HostService(core)
        report["client"] = hosts.initialize(a.client) if cmd == "init" else hosts.status()
        if cmd == "init" and getattr(a, "ui", None):
            report["ui"] = set_ui_mode(core, a.ui)
        else:
            report["ui"] = ui_status(core)
        return report
    if cmd == "ui":
        from .ui_config import set_ui_mode, ui_status
        return set_ui_mode(core, a.mode) if action == "setup" else ui_status(core)
    if cmd == "preferences":
        from .preferences import get_preferences, update_preferences
        if action == "show":
            return get_preferences(core)
        kwargs = {}
        if a.clear_default_mode:
            require(a.default_mode is None, "INVALID_INPUT", "Cannot combine --default-mode with --clear-default-mode.")
            kwargs["default_mode"] = None
        elif a.default_mode is not None:
            kwargs["default_mode"] = a.default_mode
        if a.clear_display_mode:
            require(a.display_mode is None, "INVALID_INPUT", "Cannot combine --display-mode with --clear-display-mode.")
            kwargs["preferred_display_mode"] = None
        elif a.display_mode is not None:
            kwargs["preferred_display_mode"] = a.display_mode
        require(bool(kwargs), "INVALID_INPUT", "Provide at least one preference flag to update.")
        return update_preferences(core, **kwargs)
    if cmd == "client":
        from .hosts import HostService
        hosts = HostService(core)
        if action == "list":
            return [{"client": "codex", "adapter": "ipc", "experimental": True},
                    {"client": "copilot", "adapter": None, "state": "unsupported"},
                    {"client": "manual", "adapter": None, "state": "manual"}]
        return hosts.initialize(a.type) if action == "setup" else hosts.status()
    if cmd == "skill":
        from .ui_config import get_ui_mode, install_skill, skill_source_file
        ui_mode = getattr(a, "ui", None) or get_ui_mode(core)
        if action == "path":
            return {"path": str(skill_source_file(ui_mode)), "ui_mode": ui_mode}
        return install_skill(a.to, ui_mode=ui_mode, core=core, update=bool(getattr(a, "update", False)))
    if cmd == "project":
        if action == "create":
            from .preferences import get_preferences
            mode = a.mode if a.mode is not None else (get_preferences(core)["default_mode"] or "interactive")
            return core.create(a.name, a.brief, a.source, mode, a.request_id)
        if action == "list":
            return core.list_projects()
        if action == "show":
            return core.project(a.project_id)
        if action == "events":
            return core.events(a.project_id, a.after)
        if action == "control":
            return core.control(a.project_id, a.control_action)
        if action == "update":
            return core.update_project(a.project_id, **load_json(a.input))
        if action == "export":
            from .media import export_project
            return export_project(core, a.project_id, a.output)
    if cmd == "workflow":
        return core.next_action(a.project_id)
    if cmd == "source":
        result = core.report_source_access(a.project_id, **load_json(a.input))
        try:
            from .product_browser import save_session
            save_session(core, a.project_id)
        except Exception:
            pass
        return result
    if cmd == 'browser':
        from .product_browser import open_browser, save_session, status, stop
        if action == 'open':
            return open_browser(core, a.project_id, browser=a.browser,
                                profile_scope=a.profile_scope, fresh_profile=a.fresh_profile)
        return {'status': status, 'save': save_session, 'stop': stop}[action](core, a.project_id)
    if cmd == "stage":
        if action == "list":
            return [{"id": s["id"], "title": s["title"]} for s in STAGES]
        if action == "guide":
            return {"stage": a.stage, "guidance": guidance(a.stage)}
        if action in ("schema", "template"):
            return stage_def(a.stage)[action]
        if action == "claim":
            return core.claim(a.project_id, a.stage, a.lease_seconds)
        if action == "submit":
            return core.submit(a.execution_id, load_json(a.input))
        if action in ("heartbeat", "fail"):
            return core.execution(a.execution_id, action, getattr(a, "message", ""))
        if action == "recover":
            return core.recover(a.project_id, a.stage, a.reason)
        if action == "edit":
            return core.edit(a.project_id, a.stage, a.base_revision, load_json(a.input), author="agent_on_user_request")
        if action == "regenerate":
            return core.regenerate(a.project_id, a.stage, a.base_revision, a.feedback)
    if cmd == "revision":
        return core.revision(a.project_id, a.revision_id)
    if cmd == "asset":
        return core.register_asset(a.project_id, a.path, a.kind, a.label) if action == "add" else core.asset(a.project_id, a.asset_id, verify=True)
    if cmd == "media":
        from .media import inspect
        return inspect(core, a.project_id, a.asset_id)
    if cmd == "capture":
        from .media import capture
        return capture(core, a.project_id, a.script, a.width, a.height, a.headed, a.timeout)
    if cmd == "material":
        from .media import process_material
        return process_material(core, a.project_id, load_json(a.spec))
    if cmd == "video":
        from .media import render
        return render(core, a.project_id, load_json(a.spec))
    if cmd == "tts":
        from .tts import synthesize, voices
        if action == "voices":
            return voices(core, locale=a.locale)
        return synthesize(core, a.project_id, load_json(a.spec))
    if cmd == "job":
        return core.job(a.job_id)
    if cmd == "workbench":
        from .workbench import open_workbench, serve, stop
        if action == "open":
            return open_workbench(core, a.project_id, a.stage, launch=not a.no_browser,
                                  client=a.client, thread_id=a.thread_id, theme=a.theme)
        if action == "serve":
            serve(core, a.port)
            return None
        return stop(core)
    if cmd == "mcp":
        if action == "serve":
            from .mcp_server import serve_stdio
            serve_stdio(
                core,
                csp_local_origin=a.csp_local_origin,
                csp_resource_domains=a.csp_resource_domains,
                csp_connect_domains=a.csp_connect_domains,
            )
            return None
        if action == "install":
            from .ui_config import install_mcp_config
            return install_mcp_config(
                core,
                a.client,
                config_path=a.config_path,
                csp_local_origin=a.csp_local_origin,
                csp_resource_domains=a.csp_resource_domains,
                csp_connect_domains=a.csp_connect_domains,
            )
        if action == "check":
            from .ui_config import check_mcp_server
            return check_mcp_server(
                core,
                client=a.client,
                config_path=a.config_path,
                timeout=a.timeout,
            )
        from .ui_config import mcp_server_config
        return {
            "name": "demovideo-maker",
            "server": mcp_server_config(
                core,
                csp_local_origin=a.csp_local_origin,
                csp_resource_domains=a.csp_resource_domains,
                csp_connect_domains=a.csp_connect_domains,
            ),
        }
    raise DomainError("USAGE_ERROR", "Unknown command.")


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        # Permit --json anywhere; stdout remains JSON without this flag too.
        args = list(sys.argv[1:] if argv is None else argv)
        result = dispatch(parser().parse_args([arg for arg in args if arg != "--json"]))
        if result is not None:
            print(dumps({"ok": True, "data": result}))
    except DomainError as exc:
        print(dumps({"ok": False, "error": exc.as_dict()}))
        raise SystemExit(2)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(dumps({"ok": False, "error": {"code": "INVALID_INPUT", "message": str(exc)}}))
        raise SystemExit(2)
    except KeyboardInterrupt:
        print(dumps({"ok": False, "error": {"code": "INTERRUPTED", "message": "Interrupted. Inspect task and external state before retry."}}))
        raise SystemExit(130)
    except Exception as exc:
        print(dumps({"ok": False, "error": {"code": "INTERNAL_ERROR", "message": str(exc)}}))
        raise SystemExit(1)
