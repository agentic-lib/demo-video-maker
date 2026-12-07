"""Host-specific message delivery behind one interface; no model execution here."""

from abc import ABC, abstractmethod
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading

from .core import dumps
from .errors import DomainError, require

STAGE_TITLES = {
    "product_analysis": "产品分析",
    "feature_selection": "产品分析",
    "story_design": "故事大纲",
    "shot_script": "分镜脚本",
    "material_preparation": "分镜与素材",
    "video_production": "视频制作",
}

CONFIRM_NEXT_MESSAGES = {
    "product_analysis": "已确认「产品分析」，请继续进入「故事大纲」",
    "feature_selection": "已确认「产品分析」，请继续进入「故事大纲」",
    "story_design": "已确认「故事大纲」，请继续进入「分镜与素材」",
    "shot_script": "已确认「分镜脚本」，请继续制作镜头素材",
    "material_preparation": "已确认「分镜与素材」，请继续合成演示视频",
}


def format_continuation_message(project_id, stage_id, kind="confirm"):
    title = STAGE_TITLES.get(stage_id, stage_id)
    if kind == "change":
        return f"已提交「{title}」的修改意见，请按最新反馈调整（项目 {project_id}）"
    prefix = CONFIRM_NEXT_MESSAGES.get(stage_id, f"已确认「{title}」，请继续下一步")
    return f"{prefix}（项目 {project_id}）"


class HostAdapter(ABC):
    name: str

    @abstractmethod
    def context(self, env, target_thread=None):
        """Capture legitimate host-provided connection metadata, not guessed IDs."""

    @abstractmethod
    def probe(self, context):
        """Read-only capability check."""

    @abstractmethod
    def send_continue(self, context, message, request_id):
        """Return sent/failed/unknown. A sent receipt is not completed agent work."""


class CodexAdapter(HostAdapter):
    name = "codex"

    def context(self, env, target_thread=None):
        pipe = env.get("CODEX_APP_TOOLS_PIPE_PATH")
        caller = env.get("CODEX_THREAD_ID")
        node = env.get("CODEX_MCP_NODE_PATH") or shutil.which("node")
        require(pipe and caller, "CLIENT_CONTEXT_MISSING", "Open the workbench from a Codex desktop task to bind its conversation.")
        require(node and Path(node).is_file(), "CLIENT_UNAVAILABLE", "Codex's Node runtime is unavailable.")
        return {"pipe": pipe, "node": str(Path(node).resolve()), "caller_thread": caller,
                "target_thread": target_thread or caller, "host_id": env.get("CODEX_APP_TOOLS_CALLER_HOST_ID") or "local"}

    def _invoke(self, context, operation, message="", request_id=""):
        helper = Path(__file__).parent / "host_codex.mjs"
        try:
            options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            result = subprocess.run([context["node"], str(helper)], input=dumps({"context": context,
                "operation": operation, "message": message, "request_id": request_id}),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=18, **options)
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            return {"state": "unknown" if operation == "send" else "failed", "error": "Host bridge timed out; inspect the conversation before continuing manually."}
        except (ValueError, KeyError):
            return {"state": "unknown" if operation == "send" else "failed", "error": "Invalid host bridge receipt; inspect the conversation before continuing manually."}
        except OSError:
            return {"state": "failed", "error": "Host bridge is unavailable. Reopen the workbench from the target Codex conversation."}

    def probe(self, context):
        result = self._invoke(context, "probe")
        require(result.get("state") == "ready", "CLIENT_UNAVAILABLE", result.get("error", "Codex message delivery is unavailable."))
        return {"state": "ready", "transport": "codex-app-tools-ipc", "experimental": True}

    def send_continue(self, context, message, request_id):
        return self._invoke(context, "send", message, request_id)

    def open_review(self, context, url):
        from .core import uid
        return self._invoke(context, "open", url, uid("review"))


class HostService:
    def __init__(self, core, adapters=None):
        self.core = core
        self.adapters = {"codex": CodexAdapter(), **(adapters or {})}

    def selected(self, requested="auto", env=None):
        env = os.environ if env is None else env
        if requested != "auto":
            return requested
        if env.get("CODEX_APP_TOOLS_PIPE_PATH") and env.get("CODEX_THREAD_ID"):
            return "codex"
        try:
            return json.loads((self.core.root / "client.json").read_text(encoding="utf-8"))["client"]
        except (OSError, ValueError, KeyError):
            return "manual"

    def status(self, requested="auto", env=None):
        env = os.environ if env is None else env
        client = self.selected(requested, env)
        result = {"client": client, "state": "manual", "message": "No automatic host delivery; use chat to resume."}
        if client != "manual":
            adapter = self.adapters.get(client)
            if not adapter:
                result = {"client": client, "state": "unsupported", "message": "This client has no verified adapter. CLI and web editing remain available."}
            else:
                try:
                    result = {"client": client, **adapter.probe(adapter.context(env))}
                except DomainError as exc:
                    result = {"client": client, "state": "unavailable", "message": str(exc)}
        return result

    def initialize(self, requested="auto", env=None):
        result = self.status(requested, env)
        # Adapter selection only, never a globally shared target conversation or secret.
        (self.core.root / "client.json").write_text(dumps({"client": result["client"]}), encoding="utf-8")
        return result

    def bind(self, project_id, requested="auto", target_thread=None, env=None):
        env = os.environ if env is None else env
        client = self.selected(requested, env)
        if client == "manual":
            self.core.unbind_host(project_id)
            return {"client": client, "state": "manual", "binding": None}
        adapter = self.adapters.get(client)
        if not adapter:
            self.core.unbind_host(project_id)
            return {"client": client, "state": "unsupported", "binding": None}
        try:
            try:
                context = adapter.context(env, target_thread)
            except DomainError as exc:
                # An ordinary terminal can reopen a previously bound project, but must not guess a new conversation.
                with self.core.connect() as db:
                    prior = self.core._binding(db, project_id)
                if exc.code != "CLIENT_CONTEXT_MISSING" or target_thread or not prior or prior["client"] != client:
                    raise
                context = prior["context"]
            info = adapter.probe(context)
            binding = self.core.bind_host(project_id, client, context["target_thread"], context["host_id"], context)
            return {"client": client, **info, "binding": binding}
        except DomainError as exc:
            # Keep the old explicit target visible, but do not claim the bridge is online.
            return {"client": client, "state": "unavailable", "message": str(exc),
                    "binding": self.core.project(project_id)["host_binding"]}

    def dispatch(self, key):
        claimed = self.core.claim_continuation(key)
        if claimed is None:
            return self.core.continuation(key)
        binding = claimed["binding"]
        adapter = self.adapters.get(binding["client"])
        if not adapter:
            outcome = {"state": "failed", "error": "No adapter is available for the bound client."}
        else:
            message = format_continuation_message(
                claimed["project_id"],
                claimed["stage_id"],
                claimed.get("kind") or "confirm",
            )
            try:
                outcome = adapter.send_continue(binding["context"], message, key)
            except Exception:
                outcome = {"state": "unknown", "error": "Delivery result is uncertain; inspect the conversation before continuing manually."}
        state = outcome.get("state", "unknown")
        if state not in ("sent", "failed", "unknown"):
            state = "unknown"
        self.core.finish_continuation(key, state, outcome.get("error"))
        return self.core.continuation(key)

    def schedule(self, key):
        if key:
            threading.Thread(target=self.dispatch, args=(key,), daemon=True).start()

    def recover(self):
        for key in self.core.recover_continuations():
            self.schedule(key)
