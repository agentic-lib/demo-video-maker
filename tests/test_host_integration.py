import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError, require
from demovideo_maker.hosts import HostAdapter, HostService, format_continuation_message
from test_workflow import ANALYSIS


class FakeAdapter(HostAdapter):
    name = "fake"

    def __init__(self, core, outcome="sent"):
        self.core, self.outcome = core, outcome
        self.calls = []
        self.called = threading.Event()

    def context(self, env, target_thread=None):
        require(env.get("thread"), "CLIENT_CONTEXT_MISSING", "No test conversation")
        return {"target_thread": target_thread or env["thread"], "host_id": "local", "secret": "private-context"}

    def probe(self, context):
        return {"state": "ready"}

    def send_continue(self, context, message, request_id):
        delivery = self.core.continuation(request_id)
        project = self.core.project(delivery["project_id"])
        stage = next(s for s in project["stages"] if s["id"] == delivery["stage_id"])
        self.calls.append({"target": context["target_thread"], "message": message,
                           "revision": stage["revision"], "accepted": stage["accepted_revision"],
                           "content": stage["content"], "request_id": request_id})
        self.called.set()
        return {"state": self.outcome}


class HostIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(self.temp.name)
        self.adapter = FakeAdapter(self.core)
        self.host = HostService(self.core, {"fake": self.adapter})
        self.pid, self.revision = self.project()
        self.binding = self.host.bind(self.pid, "fake", env={"thread": "thread-a"})["binding"]

    def project(self):
        pid = self.core.create("Counter", "Demo")["project_id"]
        execution = self.core.claim(pid, "product_analysis")
        return pid, self.core.submit(execution["execution_id"], ANALYSIS)["revision"]

    def confirm(self, content=None, request_id="request-a"):
        return self.core.confirm(self.pid, "product_analysis", self.revision, content,
            binding_id=self.binding["id"], continue_in_host=True, request_id=request_id)

    def assertCode(self, code, fn, *args, **kwargs):
        with self.assertRaises(DomainError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_modified_content_commits_before_delivery(self):
        result = self.confirm({**ANALYSIS, "summary": "用户修改后的内容"})
        self.assertNotEqual(result["revision"], self.revision)
        self.host.dispatch(result["delivery"]["id"])
        call = self.adapter.calls[0]
        self.assertEqual(call["revision"], call["accepted"])
        self.assertEqual(call["revision"], result["revision"])
        self.assertEqual(call["content"]["summary"], "用户修改后的内容")
        self.assertEqual(
            call["message"],
            f"已确认「产品分析」，请继续进入「故事大纲」（项目 {self.pid}）",
        )
        task = self.core.claim(self.pid, "story_design")
        self.assertEqual(task["artifacts"]["product_analysis"]["summary"], "用户修改后的内容")

    def test_save_only_does_not_queue(self):
        self.core.edit(self.pid, "product_analysis", self.revision, {**ANALYSIS, "summary": "Draft"})
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "review")
        self.assertIsNone(self.core.project(self.pid)["continuation"])
        self.assertEqual(self.adapter.calls, [])

    def test_invalid_confirmation_rolls_back_everything(self):
        self.assertCode("INVALID_ARTIFACT", self.confirm, {"summary": "Incomplete"})
        stage = self.core.project(self.pid)["stages"][0]
        self.assertEqual(stage["revision"], self.revision)
        self.assertIsNone(stage["accepted_revision"])
        with self.core.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM continuations").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_requests").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 0)

    def test_stale_revision_is_not_saved_or_sent(self):
        self.core.edit(self.pid, "product_analysis", self.revision, {**ANALYSIS, "summary": "Newer"})
        self.assertCode("REVIEW_SUPERSEDED", self.confirm, ANALYSIS)
        self.assertIsNone(self.core.project(self.pid)["continuation"])

    def test_stale_binding_rejects_old_page(self):
        self.host.bind(self.pid, "fake", env={"thread": "thread-b"})
        self.assertCode("BINDING_CHANGED", self.confirm, ANALYSIS)
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "review")

    def test_dirty_retry_reuses_revision_and_sends_once(self):
        content = {**ANALYSIS, "summary": "One click"}
        result = self.confirm(content)
        retry = self.confirm(content)
        self.assertTrue(retry["reused"])
        self.assertEqual(result["revision"], retry["revision"])
        self.assertEqual(result["delivery"]["id"], retry["delivery"]["id"])
        key = result["delivery"]["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.host.dispatch, [key] * 4))
        self.assertEqual(len(self.adapter.calls), 1)
        self.assertEqual(self.core.continuation(key)["state"], "sent")

    def test_request_id_cannot_change_content(self):
        self.confirm(ANALYSIS)
        self.assertCode("IDEMPOTENCY_CONFLICT", self.confirm, {**ANALYSIS, "summary": "Different"})

    def test_projects_deliver_to_their_own_conversations(self):
        pid, revision = self.project()
        binding = self.host.bind(pid, "fake", env={"thread": "thread-b"})["binding"]
        a = self.confirm()
        b = self.core.confirm(pid, "product_analysis", revision, binding_id=binding["id"], continue_in_host=True)
        for result in (a, b):
            self.host.dispatch(result["delivery"]["id"])
        self.assertEqual([c["target"] for c in self.adapter.calls], ["thread-a", "thread-b"])
        self.assertNotIn("private-context", json.dumps(self.core.project(self.pid)))
        self.assertNotIn("private-context", json.dumps(self.core.events(self.pid)))

    def test_rebind_invalidates_pending_without_rerouting(self):
        result = self.confirm()
        self.host.bind(self.pid, "fake", env={"thread": "thread-b"})
        self.assertEqual(self.host.dispatch(result["delivery"]["id"])["state"], "superseded")
        self.assertEqual(self.adapter.calls, [])

    def test_pause_or_cancel_suppresses_pending_delivery(self):
        for action in ("pause", "cancel"):
            with self.subTest(action=action):
                pid, revision = self.project()
                binding = self.host.bind(pid, "fake", env={"thread": "thread-a"})["binding"]
                result = self.core.confirm(pid, "product_analysis", revision,
                    binding_id=binding["id"], continue_in_host=True)
                self.core.control(pid, action)
                self.assertEqual(self.host.dispatch(result["delivery"]["id"])["state"], "superseded")
        self.assertEqual(self.adapter.calls, [])

    def test_confirmation_while_paused_does_not_queue(self):
        self.core.control(self.pid, "pause")
        result = self.confirm()
        self.assertIsNone(result["delivery"])
        self.assertEqual(result["next"]["next_action"], "paused")

    def test_failure_and_uncertainty_preserve_approval_no_retry(self):
        for state in ("failed", "unknown"):
            with self.subTest(state=state):
                pid, revision = self.project()
                binding = self.host.bind(pid, "fake", env={"thread": "thread-a"})["binding"]
                result = self.core.confirm(pid, "product_analysis", revision,
                    binding_id=binding["id"], continue_in_host=True)
                self.adapter.outcome = state
                key = result["delivery"]["id"]
                self.assertEqual(self.host.dispatch(key)["state"], state)
                self.host.dispatch(key)
                self.assertEqual(self.core.project(pid)["stages"][0]["accepted_revision"], revision)
        self.assertEqual(len(self.adapter.calls), 2)
        self.assertEqual(self.core.recover_continuations(), [])

    def test_recovery_does_not_retry_interrupted_dispatch(self):
        result = self.confirm()
        key = result["delivery"]["id"]
        self.core.claim_continuation(key)
        self.assertEqual(Core(self.temp.name).recover_continuations(), [])
        self.assertEqual(self.core.continuation(key)["state"], "unknown")
        self.host.dispatch(key)
        self.core.finish_continuation(key, "sent")
        self.assertEqual(self.core.continuation(key)["state"], "unknown")
        self.assertEqual(self.adapter.calls, [])

    def test_pending_request_survives_core_restart(self):
        key = self.confirm()["delivery"]["id"]
        self.assertEqual(Core(self.temp.name).recover_continuations(), [key])
        self.host.dispatch(key)
        self.assertEqual(len(self.adapter.calls), 1)

    def test_initialize_stores_type_not_conversation(self):
        self.assertEqual(self.host.initialize("fake", {"thread": "setup-thread"})["state"], "ready")
        self.assertEqual(json.loads((self.core.root / "client.json").read_text()), {"client": "fake"})
        self.assertEqual(self.core.project(self.pid)["host_binding"]["thread_id"], "thread-a")
        self.assertEqual(self.host.initialize("copilot", {})["state"], "unsupported")
        self.assertEqual(self.host.initialize("manual", {})["state"], "manual")

    def test_format_continuation_message_stages(self):
        pid = "p_demo123"
        self.assertEqual(
            format_continuation_message(pid, "product_analysis"),
            "已确认「产品分析」，请继续进入「故事大纲」（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "feature_selection"),
            "已确认「产品分析」，请继续进入「故事大纲」（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "story_design"),
            "已确认「故事大纲」，请继续进入「分镜与素材」（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "shot_script"),
            "已确认「分镜脚本」，请继续制作镜头素材（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "material_preparation"),
            "已确认「分镜与素材」，请继续合成演示视频（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "video_production"),
            "已确认「视频制作」，请继续下一步（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "video_production", kind="change"),
            "已提交「视频制作」的修改意见，请按最新反馈调整（项目 p_demo123）",
        )
        self.assertEqual(
            format_continuation_message(pid, "shot_script", kind="change"),
            "已提交「分镜脚本」的修改意见，请按最新反馈调整（项目 p_demo123）",
        )


if __name__ == "__main__":
    unittest.main()
