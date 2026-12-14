"""Private browser session shared by inspection and capture, with optional cross-project origin profile reuse."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
import urllib.request
from contextlib import contextmanager

from .dependencies import detect_available_browsers, tool_python
from .errors import require

VALID_BROWSERS = ("chromium", "msedge", "chrome")

_children = {}


def _find_playwright_chromium_cache():
    env_dir = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    candidates = []
    if env_dir and env_dir != "0":
        candidates.append(Path(env_dir))
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.append(Path(local_app) / "ms-playwright")
    elif sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    else:
        candidates.append(Path.home() / ".cache" / "ms-playwright")
    for base in candidates:
        if not base.is_dir():
            continue
        try:
            for entry in base.iterdir():
                if entry.is_dir() and entry.name.startswith("chromium-"):
                    for exe in (
                        entry / "chrome-win" / "chrome.exe",
                        entry / "chrome-win64" / "chrome.exe",
                        entry / "chrome-mac" / "Chromium.app" / "Contents" / "MacOS" / "Chromium",
                        entry / "chrome-linux" / "chrome",
                    ):
                        if exe.is_file():
                            return str(exe)
        except OSError:
            continue
    return None


def _default_browser(core):
    cached = None
    deps_file = core.root / "dependencies.json"
    if deps_file.is_file():
        try:
            data = json.loads(deps_file.read_text(encoding="utf-8"))
            avail = data.get("capabilities", {}).get("capture", {}).get("available_browsers")
            if isinstance(avail, list):
                cached = avail
        except (OSError, ValueError, TypeError):
            cached = None
    if cached is not None:
        available = cached
    else:
        available = detect_available_browsers(_find_playwright_chromium_cache())
    if "chromium" in available:
        return "chromium"
    for candidate in ("msedge", "chrome"):
        if candidate in available:
            return candidate
    return "chromium"


def browser_channel(browser):
    chosen = browser or "chromium"
    require(chosen in VALID_BROWSERS, "INVALID_INPUT",
            f"Unsupported browser '{chosen}'. Choose one of: {', '.join(VALID_BROWSERS)}.")
    return None if chosen == "chromium" else chosen


def normalize_origin(url):
    parsed = urlsplit((url or "").strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname.lower()
    formatted_host = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    if port is None or port == default_port:
        return f"{scheme}://{formatted_host}"
    return f"{scheme}://{formatted_host}:{port}"


def _safe_host(origin):
    host = (urlsplit(origin).hostname or "origin").lower()
    slug = re.sub(r"[^a-z0-9._-]+", "-", host).strip("-") or "origin"
    return slug[:64]


def _origin_profile_dir(core, browser, origin):
    digest = hashlib.sha256(origin.encode("utf-8")).hexdigest()[:12]
    return core.root / "private-browsers" / "origins" / f"{browser}-{_safe_host(origin)}-{digest}"


def _binding_path(core, project_id):
    return core.root / "private-browsers" / "bindings" / f"{project_id}.json"


def _read_binding(core, project_id):
    path = _binding_path(core, project_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("profile_dir"):
        return None
    return data


def _write_binding(core, project_id, binding):
    path = _binding_path(core, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "browser": binding["browser"],
        "profile_scope": binding["profile_scope"],
        "origin": binding["origin"],
        "profile_dir": str(binding["profile_dir"]),
    }
    temporary = path.with_suffix(".pending.json")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return payload


def _ensure_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)
    return path


def resolve_binding(core, project_id, browser=None, profile_scope=None, fresh_profile=False):
    project = core.project(project_id)
    if browser is not None:
        browser_channel(browser)
    if profile_scope is not None:
        require(profile_scope in ("origin", "project"), "INVALID_INPUT",
                "profile_scope must be 'origin' or 'project'.")
    origin = normalize_origin(project.get("source", ""))
    if profile_scope == "origin":
        require(origin is not None, "INVALID_INPUT",
                "Origin-scoped profile requires an HTTP(S) product source URL.")

    existing = _read_binding(core, project_id)
    legacy_dir = core.root / "private-browsers" / project_id
    has_legacy = (legacy_dir / "profile").exists() or (legacy_dir / "auth.json").exists()

    if existing is None and has_legacy and browser is None and profile_scope is None and not fresh_profile:
        return {
            "browser": "chromium",
            "profile_scope": "project",
            "origin": origin,
            "profile_dir": str(legacy_dir),
        }

    chosen_browser = browser or (existing.get("browser") if existing else None) or _default_browser(core)
    browser_channel(chosen_browser)

    if fresh_profile:
        chosen_scope = "project"
    elif profile_scope is not None:
        chosen_scope = profile_scope
    elif existing is not None and existing.get("profile_scope") in ("origin", "project"):
        chosen_scope = "project" if (existing["profile_scope"] == "origin" and origin is None) else existing["profile_scope"]
    else:
        chosen_scope = "origin" if origin is not None else "project"

    if chosen_scope == "origin":
        profile_dir = _origin_profile_dir(core, chosen_browser, origin)
    elif existing is not None and existing.get("profile_scope") == "project" and existing.get("profile_dir") and not fresh_profile and browser is None:
        profile_dir = Path(existing["profile_dir"])
    else:
        profile_dir = core.root / "private-browsers" / "projects" / project_id

    return {
        "browser": chosen_browser,
        "profile_scope": chosen_scope,
        "origin": origin,
        "profile_dir": str(profile_dir),
    }


def _binding_meta(binding):
    return {
        "browser": binding["browser"],
        "profile_scope": binding["profile_scope"],
        "origin": binding["origin"],
        "shared_profile": binding["profile_scope"] == "origin",
    }


@contextmanager
def profile_lock(path):
    with (path / 'profile.lock').open('a+b') as handle:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            require(False, 'BROWSER_BUSY', 'Another operation owns this project browser profile.')
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def location(core, project_id):
    binding = resolve_binding(core, project_id)
    return _ensure_dir(binding["profile_dir"])


def _status_for_binding(core, binding):
    path = _ensure_dir(binding["profile_dir"])
    extra = _binding_meta(binding)
    try:
        meta = json.loads((path / 'session.json').read_text(encoding='utf-8'))
        with urllib.request.urlopen(meta['cdp_url'] + '/json/version', timeout=1) as response:
            data = json.load(response)
        if data.get('webSocketDebuggerUrl') != meta['websocket']:
            return {'state': 'closed', **extra}
        return {**meta, 'state': 'open', 'controller_python': tool_python(core), **extra}
    except (OSError, ValueError):
        return {'state': 'closed', **extra}


def status(core, project_id):
    binding = resolve_binding(core, project_id)
    return _status_for_binding(core, binding)


def _stop_at(core, binding):
    path = _ensure_dir(binding["profile_dir"])
    extra = _binding_meta(binding)
    if _status_for_binding(core, binding)['state'] == 'closed':
        return {'state': 'closed', **extra}
    (path / 'stop').touch()
    for _ in range(300):
        if not (path / 'session.json').exists():
            child = _children.pop(str(path), None)
            if child is not None:
                child.wait(timeout=5)
            return {'state': 'closed', **extra}
        time.sleep(0.1)
    require(False, 'BROWSER_BUSY', 'Browser has not released its profile; do not start a second capture.')


def stop(core, project_id):
    binding = resolve_binding(core, project_id)
    return _stop_at(core, binding)


def save_session(core, project_id, timeout=5.0):
    binding = resolve_binding(core, project_id)
    path = _ensure_dir(binding["profile_dir"])
    extra = _binding_meta(binding)
    if _status_for_binding(core, binding)['state'] != 'open':
        return {'state': 'closed', 'saved': False, **extra}
    save_signal = path / 'save'
    save_signal.touch()
    deadline = time.monotonic() + max(0.2, float(timeout))
    while time.monotonic() < deadline:
        if not save_signal.exists():
            state = 'open' if (path / 'session.json').exists() else 'closed'
            return {'state': state, 'saved': True, **extra}
        if not (path / 'session.json').exists():
            save_signal.unlink(missing_ok=True)
            return {'state': 'closed', 'saved': False, **extra}
        time.sleep(0.05)
    save_signal.unlink(missing_ok=True)
    state = 'open' if (path / 'session.json').exists() else 'closed'
    return {'state': state, 'saved': False, **extra}


def _clear_profile_data(path):
    with profile_lock(path):
        (path / 'auth.json').unlink(missing_ok=True)
        (path / 'auth.pending.json').unlink(missing_ok=True)
        profile_sub = path / 'profile'
        if profile_sub.exists():
            shutil.rmtree(profile_sub)


def open_browser(core, project_id, browser=None, profile_scope=None, fresh_profile=False):
    project = core.project(project_id)
    require(urlsplit(project['source']).scheme in ('http', 'https'), 'INVALID_INPUT', 'Product source must be an HTTP(S) URL.')
    previous_binding = resolve_binding(core, project_id)
    target_binding = resolve_binding(core, project_id, browser=browser, profile_scope=profile_scope, fresh_profile=fresh_profile)

    if fresh_profile:
        _stop_at(core, previous_binding)
        if target_binding["profile_dir"] != previous_binding["profile_dir"]:
            _stop_at(core, target_binding)
        target_path = _ensure_dir(target_binding["profile_dir"])
        _clear_profile_data(target_path)
    else:
        if target_binding["profile_dir"] != previous_binding["profile_dir"]:
            if _status_for_binding(core, previous_binding)['state'] == 'open':
                _stop_at(core, previous_binding)
        current = _status_for_binding(core, target_binding)
        if current['state'] == 'open':
            _write_binding(core, project_id, target_binding)
            return current

    _write_binding(core, project_id, target_binding)
    path = _ensure_dir(target_binding["profile_dir"])
    (path / 'stop').unlink(missing_ok=True)
    (path / 'save').unlink(missing_ok=True)
    env = os.environ.copy()
    env['PYTHONPATH'] = str(Path(__file__).parent.parent) + os.pathsep + env.get('PYTHONPATH', '')
    with (path / 'browser.log').open('wb') as log:
        child = subprocess.Popen(
            [tool_python(core), '-m', 'demovideo_maker.product_browser', str(path), project['source'], target_binding['browser']],
            stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
        _children[str(path)] = child
    for _ in range(150):
        current = _status_for_binding(core, target_binding)
        if current['state'] == 'open':
            return current
        if child.poll() is not None:
            break
        time.sleep(0.1)
    require(False, 'BROWSER_START_FAILED', 'Product browser did not start; inspect private browser.log.')


def restore(context, path):
    state_file = path / 'auth.json'
    if state_file.exists():
        state = json.loads(state_file.read_text(encoding='utf-8'))
        require(hasattr(context, 'set_storage_state'), 'DEPENDENCY_OUTDATED',
                'Shared browser authentication requires Playwright 1.65+. Update the capture capability.')
        context.set_storage_state({'cookies': state['cookies'], 'origins': state.get('origins', [])})
        sessions = state.get('sessions', {})
        context.add_init_script('(() => { const saved = ' + json.dumps(sessions) + '; if (saved[location.origin]) { for (const [k,v] of Object.entries(saved[location.origin])) { if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k,v); } } })()')


def save(context, path):
    sessions = {}
    for page in context.pages:
        try:
            item = page.evaluate('({origin:location.origin, values:{...sessionStorage}})')
            if item['origin'] != 'null':
                sessions[item['origin']] = item['values']
        except Exception:
            pass
    # Explicit snapshots also cover session-only Chromium storage that a clean
    # close may discard. This file must never be registered as a project asset.
    state = context.storage_state(indexed_db=True)
    state['sessions'] = sessions
    temporary = path / 'auth.pending.json'
    temporary.write_text(json.dumps(state), encoding='utf-8')
    temporary.replace(path / 'auth.json')


def main():
    import sys
    from playwright.sync_api import sync_playwright
    path, url = Path(sys.argv[1]), sys.argv[2]
    browser = sys.argv[3] if len(sys.argv) > 3 else 'chromium'
    channel = browser_channel(browser)
    launch_kwargs = {
        'headless': False,
        'args': ['--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0'],
    }
    if channel is not None:
        launch_kwargs['channel'] = channel
    with profile_lock(path), sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(str(path / 'profile'), **launch_kwargs)
        try:
            restore(context, path)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until='domcontentloaded')
            port, suffix = (path / 'profile' / 'DevToolsActivePort').read_text().splitlines()[:2]
            (path / 'session.json').write_text(json.dumps({
                'cdp_url': 'http://127.0.0.1:' + port,
                'websocket': 'ws://127.0.0.1:' + port + suffix,
                'browser_ref': 'demovideo-browser/' + path.name,
                'browser': browser,
            }), encoding='utf-8')
            while context.pages and not (path / 'stop').exists():
                save_signal = path / 'save'
                if save_signal.exists():
                    try:
                        save(context, path)
                    finally:
                        save_signal.unlink(missing_ok=True)
                context.pages[0].wait_for_timeout(200)
            if context.pages:
                save(context, path)
        finally:
            context.close()
            (path / 'save').unlink(missing_ok=True)
            (path / 'session.json').unlink(missing_ok=True)


if __name__ == '__main__':
    main()
