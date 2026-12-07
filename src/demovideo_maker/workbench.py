"""On-demand loopback UI. CLI workflows never depend on this process."""

from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from .core import Core, dumps
from .errors import DomainError, require
from .hosts import HostService


_CHILDREN = {}
MEDIA_STREAM_PROTOCOL = 3


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, core, port=0, host_service=None):
        self.core = core
        self.host_service = host_service or HostService(core)
        self.token = secrets.token_urlsafe(32)
        self.instance = secrets.token_hex(16)
        self.review_views = {}
        self.review_lock = threading.Lock()
        self.stream_tokens = {}
        self.export_tokens = {}
        self.stream_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"

    def issue_stream_token(self, project_id, asset_id, ttl=3600):
        asset = self.core.asset(project_id, asset_id)
        path = Path(asset["absolute_path"])
        require(path.is_file(), "NOT_FOUND", "Asset file not found.")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        safe_media = mime.startswith(("video/", "audio/")) or mime in ("image/png", "image/jpeg", "image/webp", "image/gif")
        require(safe_media, "INVALID_INPUT", "Only video, audio, or image assets can be streamed.")
        token = secrets.token_urlsafe(24)
        now_t = time.monotonic()
        with self.stream_lock:
            self.stream_tokens = {k: v for k, v in self.stream_tokens.items() if v["expires"] > now_t}
            self.stream_tokens[token] = {"project_id": project_id, "asset_id": asset_id, "expires": now_t + ttl}
        return token

    def resolve_stream_token(self, token):
        now_t = time.monotonic()
        with self.stream_lock:
            entry = self.stream_tokens.get(token)
            if not entry or entry["expires"] <= now_t:
                self.stream_tokens.pop(token, None)
                return None
            return entry["project_id"], entry["asset_id"]

    def issue_export_token(self, project_id, ttl=3600):
        self.core.project(project_id)
        token = secrets.token_urlsafe(24)
        now_t = time.monotonic()
        with self.stream_lock:
            self.export_tokens = {k: v for k, v in self.export_tokens.items() if v["expires"] > now_t}
            self.export_tokens[token] = {"project_id": project_id, "expires": now_t + ttl}
        return token

    def resolve_export_token(self, token):
        now_t = time.monotonic()
        with self.stream_lock:
            entry = self.export_tokens.get(token)
            if not entry or entry["expires"] <= now_t:
                self.export_tokens.pop(token, None)
                return None
            return entry["project_id"]

    def touch_review(self, project_id, view_id, binding_id):
        require(isinstance(view_id, str) and 0 < len(view_id) <= 100, "INVALID_INPUT", "Invalid view ID.")
        with self.review_lock:
            stamp = time.monotonic()
            self.review_views = {k: v for k, v in self.review_views.items() if stamp - v["seen"] < 30}
            key = (project_id, view_id)
            view = self.review_views.get(key)
            if not view or view["binding_id"] != binding_id:
                view = {"binding_id": binding_id, "request": None, "seen": stamp}
                self.review_views[key] = view
            view["seen"] = stamp
            request = view["request"]
            return {k: request[k] for k in ("id", "stage", "theme")} if request else None

    def acknowledge_review(self, project_id, view_id, request_id):
        with self.review_lock:
            request = (self.review_views.get((project_id, view_id)) or {}).get("request")
            if request and request["id"] == request_id:
                request["ack"].set()
                return True
            return False

    def reuse_review(self, project_id, binding_id, stage, theme, timeout=2.8):
        with self.review_lock:
            candidates = [(key, v) for key, v in self.review_views.items()
                          if key[0] == project_id and v["binding_id"] == binding_id
                          and time.monotonic() - v["seen"] < 5]
            if not candidates:
                return False
            key, view = max(candidates, key=lambda pair: pair[1]["seen"])
            request = {"id": secrets.token_hex(16), "stage": stage, "theme": theme, "ack": threading.Event()}
            if view["request"]:
                # Last request wins; concurrent callers must not open duplicate panels.
                view["request"]["ack"].set()
            view["request"] = request
        acknowledged = request["ack"].wait(timeout)
        with self.review_lock:
            if self.review_views.get(key, {}).get("request") is request:
                view["request"] = None
        return acknowledged

    def metadata(self):
        return {
            "port": self.server_port,
            "origin": self.origin,
            "token": self.token,
            "instance": self.instance,
            "pid": os.getpid(),
            "review_protocol": 4,
            "media_stream_bridge": True,
            "media_stream_protocol": MEDIA_STREAM_PROTOCOL,
            "artifact_export": True,
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "DemoVideoMaker"

    def log_message(self, fmt, *args):
        pass  # URLs can contain sensitive data; do not emit access logs.

    def _headers(self, code, content_type="application/json; charset=utf-8", length=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        if length is not None:
            self.send_header("Content-Length", str(length))

    def _json(self, value, code=200, cookie=False):
        data = dumps({"ok": True, "data": value} if code < 400 else value).encode("utf-8")
        self._headers(code, length=len(data))
        if cookie:
            self.send_header("Set-Cookie", f"dvm_session={self.server.token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, authenticated=True, mutation=False, allow_cross_origin_media=False):
        require(self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}", "FORBIDDEN", "Invalid Host.")
        origin = self.headers.get("Origin")
        if not allow_cross_origin_media:
            require(origin is None or origin == self.server.origin, "FORBIDDEN", "Cross-origin requests are forbidden.")
        if mutation:
            require(origin == self.server.origin, "FORBIDDEN", "A same-origin request is required.")
            require(self.headers.get("Content-Type", "").split(';')[0] == "application/json", "FORBIDDEN", "JSON content type required.")
        if authenticated:
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if not token:
                cookie = SimpleCookie()
                cookie.load(self.headers.get("Cookie", ""))
                token = cookie["dvm_session"].value if "dvm_session" in cookie else ""
            require(hmac.compare_digest(token, self.server.token), "UNAUTHORIZED", "Open this workbench from the CLI to establish a session.")

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)

    def _handle(self, mutation):
        try:
            path = urllib.parse.urlsplit(self.path).path
            is_media_stream = (not mutation) and (path.startswith("/media-stream/") or path.startswith("/artifact-export/"))
            self._guard(authenticated=path.startswith("/api/"), mutation=mutation, allow_cross_origin_media=is_media_stream)
            if mutation:
                size = int(self.headers.get("Content-Length", 0))
                require(0 < size <= 2 * 1024 * 1024, "INVALID_INPUT", "JSON request must be at most 2 MiB.")
                body = json.loads(self.rfile.read(size))
                self._post(path, body)
            else:
                self._get(path)
        except DomainError as exc:
            code = 401 if exc.code == "UNAUTHORIZED" else 403 if exc.code == "FORBIDDEN" else 404 if exc.code == "NOT_FOUND" else 409 if exc.code in ("REVISION_CONFLICT", "REVIEW_SUPERSEDED", "INPUT_STALE", "BINDING_CHANGED") else 422
            self._json({"ok": False, "error": exc.as_dict()}, code)
        except (ValueError, KeyError, TypeError) as exc:
            self._json({"ok": False, "error": {"code": "INVALID_INPUT", "message": str(exc)}}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self._json({"ok": False, "error": {"code": "INTERNAL_ERROR", "message": "Unexpected server error. Check project state before retrying."}}, 500)

    def _get(self, path):
        core = self.server.core
        if path == "/health":
            return self._json({
                "instance": self.server.instance,
                "review_protocol": 4,
                "media_stream_bridge": True,
                "media_stream_protocol": MEDIA_STREAM_PROTOCOL,
                "artifact_export": True,
            })
        if path == "/api/projects":
            return self._json(core.list_projects())
        match = re.fullmatch(r"/api/projects/(p_[a-f0-9]+)/?(.*)", path)
        if match:
            project_id, rest = match.groups()
            if not rest:
                project = core.project(project_id)
                from .chapters import video_chapters
                project['video_chapters'] = video_chapters(core, project)
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)
                if query.get("view_id"):
                    owner = query.get("view_owner", [(project["host_binding"] or {}).get("id")])[0] or None
                    project["review_owner"] = owner
                    project["review_request"] = self.server.touch_review(project_id, query["view_id"][0], owner)
                return self._json(project)
            if rest == "events":
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                return self._json(core.events(project_id, int(query.get("after", [0])[0])))
            if rest == "export":
                return self._serve_artifact_export(project_id)
            if rest.startswith("assets/"):
                asset = core.asset(project_id, rest.removeprefix("assets/"))
                asset_path = Path(asset["absolute_path"])
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                download = query.get("download", [""])[0] in ("1", "true")
                download_name = f"{project_id}-demo{asset_path.suffix or '.mp4'}" if download else None
                return self._file(asset_path, asset=True, download_name=download_name)
        if path.startswith("/media-stream/"):
            stream_token = path.removeprefix("/media-stream/")
            resolved = self.server.resolve_stream_token(stream_token)
            require(resolved is not None, "UNAUTHORIZED", "Media stream token is invalid or expired.")
            project_id, asset_id = resolved
            asset = core.asset(project_id, asset_id)
            asset_path = Path(asset["absolute_path"])
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            download = query.get("download", [""])[0] in ("1", "true")
            download_name = f"{project_id}-demo{asset_path.suffix or '.mp4'}" if download else None
            return self._file(asset_path, asset=True, cross_origin_media=True, download_name=download_name)
        if path.startswith("/artifact-export/"):
            export_token = path.removeprefix("/artifact-export/")
            project_id = self.server.resolve_export_token(export_token)
            require(project_id is not None, "UNAUTHORIZED", "Artifact export token is invalid or expired.")
            return self._serve_artifact_export(project_id, cross_origin_media=True)
        web = Path(__file__).parent / "web"
        if path in ("/app.js", "/style.css"):
            return self._file(web / path[1:])
        if path == "/" or re.fullmatch(r"/projects/p_[a-f0-9]+", path):
            return self._file(web / "index.html")
        raise DomainError("NOT_FOUND", "Route not found.")

    def _post(self, path, body):
        core = self.server.core
        if path == "/api/session":
            return self._json({"connected": True}, cookie=True)
        if path == "/api/shutdown":
            self._json({"stopping": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        match = re.fullmatch(r"/api/projects/(p_[a-f0-9]+)/(.*)", path)
        require(match is not None, "NOT_FOUND", "Route not found.")
        project_id, rest = match.groups()
        if rest == "review/ack":
            return self._json({"acknowledged": self.server.acknowledge_review(project_id, body["view_id"], body["request_id"])})
        if rest == "review/reuse":
            project = core.project(project_id)
            binding_id = (project["host_binding"] or {}).get("id")
            require(binding_id == body.get("binding_id"), "BINDING_CHANGED", "Conversation binding changed.")
            target = body.get("stage")
            require(target is None or any(s["id"] == target for s in project["stages"]), "UNKNOWN_STAGE", "Unknown stage.")
            theme = body.get("theme", "auto")
            require(theme in ("auto", "light", "dark"), "INVALID_INPUT", "Unknown theme.")
            return self._json({"reused": self.server.reuse_review(project_id, binding_id, target, theme)})
        if rest == "settings":
            return self._json(core.update_project(project_id, body["base_version"], body["brief"], body["mode"]))
        if rest == "control":
            return self._json(core.control(project_id, body["action"]))
        if rest == "changes":
            value = core.request_change(project_id, **body)
            self.server.host_service.schedule((value.get("delivery") or {}).get("id"))
            return self._json(value)
        if rest == "export-token":
            token = self.server.issue_export_token(project_id)
            return self._json({"export_token": token, "export_url": f"{self.server.origin}/artifact-export/{token}"})
        if rest == "export-video":
            asset_id = body.get("asset_id") if isinstance(body, dict) else None
            return self._json(export_and_reveal_video(core, project_id, asset_id=asset_id, reveal=True))
        stream_match = re.fullmatch(r"assets/(asset_[a-f0-9]+)/stream-token", rest)
        if stream_match:
            asset_id = stream_match.group(1)
            token = self.server.issue_stream_token(project_id, asset_id)
            return self._json({"stream_token": token, "stream_url": f"{self.server.origin}/media-stream/{token}"})
        action = re.fullmatch(r"stages/([a-z_]+)/(save|confirm|regenerate)", rest)
        require(action is not None, "NOT_FOUND", "Route not found.")
        stage, operation = action.groups()
        if operation == "save":
            value = core.edit(project_id, stage, body["base_revision"], body["content"])
        elif operation == "confirm":
            value = core.confirm(project_id, stage, body["revision"], body.get("content"),
                                 binding_id=body.get("binding_id"), continue_in_host=True,
                                 request_id=body.get("request_id"))
            self.server.host_service.schedule((value.get("delivery") or {}).get("id"))
        else:
            value = core.regenerate(project_id, stage, body["revision"], body["feedback"])
        self._json(value)

    def _serve_artifact_export(self, project_id, cross_origin_media=False):
        from .media import export_project
        with tempfile.TemporaryDirectory(prefix="dvm_export_") as tmpdir:
            zip_path = Path(tmpdir) / f"{project_id}-artifacts.zip"
            export_project(self.server.core, project_id, zip_path, allow_unconfirmed=True)
            self._file(
                zip_path,
                asset=True,
                cross_origin_media=cross_origin_media,
                download_name=f"{project_id}-artifacts.zip",
                force_mime="application/zip",
            )

    def _file(self, path, asset=False, cross_origin_media=False, download_name=None, force_mime=None):
        require(path.is_file(), "NOT_FOUND", "File not found.")
        mime = force_mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        safe_media = mime.startswith(("video/", "audio/")) or mime in ("image/png", "image/jpeg", "image/webp", "image/gif")
        if asset and not safe_media and not force_mime:
            mime = "application/octet-stream"
        size = path.stat().st_size
        start, end = 0, size - 1
        range_header = self.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not match or not any(match.groups()):
                self.send_error(416)
                return
            if not match[1]:
                start = max(0, size - int(match[2]))
            else:
                start = int(match[1])
                end = min(end, int(match[2])) if match[2] else end
            if start > end or start >= size:
                self.send_error(416)
                return
        self._headers(206 if range_header else 200, mime, end - start + 1)
        self.send_header("Accept-Ranges", "bytes")
        if cross_origin_media and (safe_media or force_mime == "application/zip"):
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
            self.send_header("Access-Control-Allow-Origin", "*")
        if download_name:
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", download_name)
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        elif asset and not safe_media:
            self.send_header("Content-Disposition", "attachment")
        if range_header:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as source:
            source.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = source.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def metadata_path(core):
    return core.root / "workbench.json"


def existing(core):
    try:
        meta = json.loads(metadata_path(core).read_text(encoding="utf-8"))
        require(meta["origin"] == f"http://127.0.0.1:{int(meta['port'])}", "INVALID_INPUT", "Invalid workbench metadata.")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(meta["origin"] + "/health", timeout=1) as response:
            health = json.load(response)["data"]
        meta["review_protocol"] = health.get("review_protocol", 0)
        meta["media_stream_bridge"] = bool(health.get("media_stream_bridge", False))
        meta["media_stream_protocol"] = health.get("media_stream_protocol", 0)
        meta["artifact_export"] = bool(health.get("artifact_export", False))
        return meta if health["instance"] == meta["instance"] else None
    except (OSError, ValueError, KeyError, TypeError, DomainError):
        return None


def _supports_media_stream(meta):
    if not meta:
        return False
    try:
        proto = int(meta.get("media_stream_protocol") or 0)
    except (ValueError, TypeError):
        proto = 0
    return meta.get("media_stream_bridge") is True and proto >= MEDIA_STREAM_PROTOCOL


def _stop_stale_server(core, meta):
    """Gracefully stop an outdated workbench server process so a newer version can start."""
    if not meta:
        return
    origin = meta.get("origin")
    token = meta.get("token")
    instance = meta.get("instance")
    if origin and token:
        try:
            req = urllib.request.Request(
                origin + "/api/shutdown",
                data=b"{}",
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + token, "Origin": origin},
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=3) as response:
                json.load(response)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    child = _CHILDREN.pop(instance, None) if instance else None
    if child is not None:
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not existing(core):
            break
        time.sleep(0.05)

    # Fallback: terminate validated PID if HTTP shutdown did not stop the old process.
    if existing(core):
        pid = meta.get("pid")
        if isinstance(pid, int) and pid > 0 and pid != os.getpid():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if not existing(core):
                    break
                time.sleep(0.05)

    # Remove stale metadata file only when the old instance is no longer responding.
    if not existing(core) and instance:
        path = metadata_path(core)
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
            if current.get("instance") == instance:
                path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def serve(core, port=0):
    core.finalize_deliveries()
    server = WorkbenchServer(core, port)
    meta = server.metadata()
    path = metadata_path(core)
    temp = path.with_suffix("." + server.instance + ".tmp")
    temp.write_text(dumps(meta), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)
    print(dumps({"ok": True, "data": {"origin": server.origin, "pid": os.getpid()}}), flush=True)
    server.host_service.recover()
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
            if current.get("instance") == server.instance:
                path.unlink()
        except (OSError, ValueError):
            pass


def _ensure_server(core, *, require_media_stream=False):
    meta = existing(core)
    if meta and require_media_stream and (meta.get("review_protocol", 4) != 4 or not _supports_media_stream(meta)):
        _stop_stale_server(core, meta)
        meta = None
    require(not meta or meta.get("review_protocol", 4) == 4, "WORKBENCH_RESTART_REQUIRED",
            "Save any open drafts, then stop and reopen the workbench to load the updated review API. Project data is preserved.")
    if not meta:
        lock = core.root / "workbench-start.lock"
        owner = False
        child = None
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            owner = True
        except FileExistsError:
            pass
        try:
            if owner:
                env = os.environ.copy()
                env["PYTHONPATH"] = str(Path(__file__).parent.parent) + os.pathsep + env.get("PYTHONPATH", "")
                options = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                with (core.root / "workbench.log").open("ab") as log:
                    child = subprocess.Popen([sys.executable, "-m", "demovideo_maker", "--data-dir", str(core.root),
                        "workbench", "serve"], stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, **options)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                meta = existing(core)
                if meta:
                    break
                time.sleep(0.1)
            require(meta is not None, "WORKBENCH_UNAVAILABLE", "Workbench did not start. Inspect workbench.log; remove a stale workbench-start.lock only after checking no startup is active.")
            if child is not None:
                # Windows venv redirectors can have a different PID from the server.
                _CHILDREN[meta["instance"]] = child
        finally:
            if owner:
                lock.unlink(missing_ok=True)
    return meta


def ensure_local_origin(core, start_server=True):
    """Return the loopback workbench origin (starting or upgrading the server if needed) without modifying host bindings."""
    meta = _ensure_server(core, require_media_stream=True) if start_server else existing(core)
    return meta.get("origin") if meta else None


def _request_stream_url(meta, project_id, asset_id):
    req = urllib.request.Request(
        f"{meta['origin']}/api/projects/{project_id}/assets/{asset_id}/stream-token",
        data=b"{}",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + meta["token"], "Origin": meta["origin"]},
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=5) as response:
            return json.load(response)["data"]["stream_url"], response.status
    except urllib.error.HTTPError as exc:
        return None, exc.code
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def _request_export_url(meta, project_id):
    req = urllib.request.Request(
        f"{meta['origin']}/api/projects/{project_id}/export-token",
        data=b"{}",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + meta["token"], "Origin": meta["origin"]},
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=5) as response:
            return json.load(response)["data"]["export_url"], response.status
    except urllib.error.HTTPError as exc:
        return None, exc.code
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def ensure_local_preview(core, project_id, asset_id=None, stage="video_production", theme="auto", start_server=True):
    """Ensure local loopback preview URL, optional Range-stream URL, and artifact export URL without modifying host bindings or opening a browser."""
    core.project(project_id)
    meta = _ensure_server(core, require_media_stream=True) if start_server else existing(core)
    if not meta:
        return {"available": False, "workbench_url": None, "video_stream_url": None, "artifact_export_url": None}
    query = "?" + urllib.parse.urlencode({**({"stage": stage} if stage else {}), "theme": theme})
    video_stream_url = None
    if asset_id:
        video_stream_url, status = _request_stream_url(meta, project_id, asset_id)
        if status == 404 and start_server:
            _stop_stale_server(core, meta)
            meta = _ensure_server(core, require_media_stream=True)
            if meta:
                video_stream_url, _ = _request_stream_url(meta, project_id, asset_id)
    if not meta:
        return {"available": False, "workbench_url": None, "video_stream_url": None, "artifact_export_url": None}
    artifact_export_url, export_status = _request_export_url(meta, project_id)
    if export_status == 404 and start_server:
        _stop_stale_server(core, meta)
        meta = _ensure_server(core, require_media_stream=True)
        if meta:
            artifact_export_url, _ = _request_export_url(meta, project_id)
            if asset_id:
                video_stream_url, _ = _request_stream_url(meta, project_id, asset_id)
    if not meta:
        return {"available": False, "workbench_url": None, "video_stream_url": None, "artifact_export_url": None}
    workbench_url = f"{meta['origin']}/projects/{project_id}{query}#token={meta['token']}"
    return {
        "available": True,
        "origin": meta["origin"],
        "pid": meta["pid"],
        "workbench_url": workbench_url,
        "video_stream_url": video_stream_url,
        "artifact_export_url": artifact_export_url,
    }


def open_workbench(core, project_id, stage=None, launch=True, client="auto", thread_id=None, theme="auto"):
    project = core.project(project_id)
    if stage:
        from .stages import stage_def
        stage_def(stage, project["workflow_version"])
    require(theme in ("auto", "dark", "light"), "INVALID_INPUT", "Unknown theme.")
    hosts = HostService(core)
    meta = existing(core)
    require(not meta or meta.get("review_protocol", 4) == 4, "WORKBENCH_RESTART_REQUIRED",
            "Save any open drafts, then stop and reopen the workbench to load the updated review API. Project data is preserved.")
    host = hosts.bind(project_id, client, thread_id)
    if not meta:
        meta = _ensure_server(core)
    query = "?" + urllib.parse.urlencode({**({"stage": stage} if stage else {}), "theme": theme})
    url = f"{meta['origin']}/projects/{project_id}{query}#token={meta['token']}"
    presentation = {"state": "not_opened"}
    if launch:
        if host["client"] == "codex":
            if host["state"] == "ready":
                with core.connect() as db:
                    binding = core._binding(db, project_id)
                if reuse_review(meta, project_id, binding["id"], stage, theme):
                    presentation = {"state": "sent", "reused": True}
                else:
                    presentation = hosts.adapters["codex"].open_review(binding["context"], url)
                    presentation["reused"] = False
            else:
                presentation = {"state": "unavailable", "message": "Use the host's browser panel to open the returned URL; no external browser was opened."}
        else:
            webbrowser.open(url)
            presentation = {"state": "external_browser"}
    return {"url": url, "pid": meta["pid"], "host": host, "presentation": presentation,
            "note": "Session link contains a local credential; do not publish it. CLI works without this server."}


def reuse_review(meta, project_id, binding_id, stage, theme):
    request = urllib.request.Request(meta["origin"] + "/api/projects/" + project_id + "/review/reuse",
        data=dumps({"binding_id": binding_id, "stage": stage, "theme": theme}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + meta["token"], "Origin": meta["origin"]})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as response:
            return json.load(response)["data"]["reused"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _safe_export_stem(name, fallback):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(name or ""))
    cleaned = re.sub(r"\s+", "-", cleaned.strip()).strip(".- ")
    return cleaned or str(fallback)


def export_video_file(core, project_id, asset_id=None):
    project = core.project(project_id)
    target_asset_id = asset_id
    if not target_asset_id:
        video_stage = next((s for s in project["stages"] if s["id"] == "video_production"), None)
        content = (video_stage or {}).get("content") or {}
        target_asset_id = content.get("video_asset_id")
    require(bool(target_asset_id), "NOT_FOUND", "No video asset available to export.")
    asset = core.asset(project_id, target_asset_id, verify=False)
    source_path = Path(asset["absolute_path"])
    require(source_path.is_file(), "NOT_FOUND", "Video asset file not found.")
    ext = source_path.suffix or ".mp4"
    stem = _safe_export_stem(project.get("name"), project_id)
    filename = f"{stem}-demo{ext}"
    export_dir = core.root / "projects" / project_id / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    export_path = export_dir / filename
    shutil.copy2(source_path, export_path)
    return {
        "path": str(export_path),
        "filename": export_path.name,
        "asset_id": target_asset_id,
    }


def reveal_in_file_manager(file_path):
    path = Path(file_path).resolve()
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", f"/select,{str(path)}"])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])
        return True
    except OSError:
        return False


def export_and_reveal_video(core, project_id, asset_id=None, reveal=True):
    result = export_video_file(core, project_id, asset_id=asset_id)
    revealed = reveal_in_file_manager(result["path"]) if reveal else False
    return {**result, "revealed": revealed}


def stop(core):
    meta = existing(core)
    if not meta:
        return {"stopped": True, "was_running": False}
    request = urllib.request.Request(meta["origin"] + "/api/shutdown", data=b"{}", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + meta["token"], "Origin": meta["origin"]})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        json.load(response)
    child = _CHILDREN.pop(meta["instance"], None)
    if child:
        child.wait(timeout=10)
    else:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not existing(core):
                break
            time.sleep(0.05)
    return {"stopped": True, "was_running": True}
