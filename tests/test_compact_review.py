import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError
from demovideo_maker.hosts import HostService
from demovideo_maker.workbench import open_workbench
from test_host_integration import FakeAdapter
from test_workflow import ANALYSIS, SHOTS, STORY


class CompactReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(self.temp.name)
        self.pid = self.core.create("Review", "Demo")["project_id"]
        self.adapter = FakeAdapter(self.core)
        self.host = HostService(self.core, {"fake": self.adapter})
        self.binding = self.host.bind(self.pid, "fake", env={"thread": "review-thread"})["binding"]
        self.accept("product_analysis", ANALYSIS)
        self.accept("story_design", STORY)
        self.shots = {**SHOTS, "scenes": [copy.deepcopy(SHOTS["scenes"][0]), {**SHOTS["scenes"][0], "id": "s2"}]}
        self.accept("shot_script", self.shots)
        asset_file = Path(self.temp.name) / "fixture.png"
        asset_file.write_bytes(b"synthetic-unit-fixture")
        self.asset = self.core.register_asset(self.pid, asset_file, "image")
        self.material = {"materials": [{"scene_id": id, "asset_id": self.asset["id"]} for id in ("s1", "s2")], "report": "Test"}
        self.accept("material_preparation", self.material)

    def accept(self, name, content):
        task = self.core.claim(self.pid, name)
        revision = self.core.submit(task["execution_id"], content)["revision"]
        self.core.confirm(self.pid, name, revision)
        return revision

    def video(self):
        # Structural workflow tests, not media validation; real media covered separately.
        path = Path(self.temp.name) / "fixture.mp4"
        path.write_bytes(b"synthetic-unit-fixture")
        asset = self.core.register_asset(self.pid, path, "video", metadata={"verified_media": True})
        source = self.core.register_asset(self.pid, path, "source")
        return self.accept("video_production", {"video_asset_id": asset["id"], "source_asset_ids": [source["id"]], "rebuild_instructions": "Fixture"})

    def change(self, revision, scope="video", scene_id=None, request_id="change-1"):
        return self.core.request_change(self.pid, revision, "Make it clearer", scope, scene_id,
            binding_id=self.binding["id"], request_id=request_id)

    def test_edit_one_shot_reuses_only_unchanged_material(self):
        shots = self.core.project(self.pid)["stages"][2]
        changed = copy.deepcopy(self.shots)
        changed["scenes"][0]["narration"] = "Changed narration"
        self.core.confirm(self.pid, "shot_script", shots["revision"], changed)
        task = self.core.claim(self.pid, "material_preparation")
        self.assertEqual(task["material_plan"]["pending_scene_ids"], ["s1"])
        self.assertEqual([m["scene_id"] for m in task["material_plan"]["reusable_materials"]], ["s2"])

    def test_upstream_change_does_not_silently_reuse_old_material(self):
        analysis = self.core.project(self.pid)["stages"][0]
        self.core.confirm(self.pid, "product_analysis", analysis["revision"], {**ANALYSIS, "summary": "New direction"})
        self.accept("story_design", STORY)
        self.accept("shot_script", self.shots)
        self.assertEqual(self.core.project(self.pid)["scene_materials"]["reusable_materials"], [])

    def test_video_only_change_keeps_approved_materials_and_delivers_once(self):
        revision = self.video()
        result = self.change(revision)
        self.assertEqual(result["next"]["stage"], "video_production")
        self.assertTrue(all(s["state"] == "accepted" for s in self.core.project(self.pid)["stages"][:-1]))
        retry = self.change(revision)
        self.assertTrue(retry["reused"])
        self.host.dispatch(result["delivery"]["id"])
        self.host.dispatch(retry["delivery"]["id"])
        self.assertEqual(len(self.adapter.calls), 1)
        self.assertEqual(
            self.adapter.calls[0]["message"],
            f"已提交「视频制作」的修改意见，请按最新反馈调整（项目 {self.pid}）",
        )
        self.assertIn('"scope":"video"', self.core.claim(self.pid, "video_production")["requested_change"])

    def test_interactive_final_delivery_and_replacement_need_no_confirmation(self):
        revision = self.video()
        project = self.core.project(self.pid)
        self.assertEqual(project["status"], "completed")
        self.assertEqual(project["stages"][-1]["accepted_revision"], revision)
        result = self.change(revision)
        self.assertEqual(self.core.project(self.pid)["stages"][-1]["state"], "ready")
        task = self.core.claim(self.pid, "video_production")
        delivered = self.core.submit(task["execution_id"], task["previous_output"])
        self.assertEqual(delivered["next"]["next_action"], "completed")
        self.assertNotEqual(delivered["revision"], revision)
        self.assertEqual(self.core.project(self.pid)["stages"][-1]["accepted_revision"], delivered["revision"])
        with self.core.connect() as db:
            approval = db.execute("SELECT actor FROM approvals WHERE revision=?", (delivered["revision"],)).fetchone()
        self.assertEqual(approval["actor"], "delivery_policy")

    def test_existing_final_review_is_upgraded_idempotently(self):
        revision = self.video()
        with self.core.transaction() as db:
            db.execute("UPDATE stages SET state='awaiting_review',accepted_revision=NULL WHERE project_id=? AND id='video_production'", (self.pid,))
            db.execute("DELETE FROM approvals WHERE revision=?", (revision,))
        self.assertEqual(self.core.finalize_deliveries()["adopted"], [self.pid])
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "completed")
        self.assertEqual(self.core.finalize_deliveries()["adopted"], [])
        self.assertIsNone(self.core.project(self.pid)["continuation"])

    def test_existing_corrupt_video_is_never_marked_delivered(self):
        self.video()
        with self.core.transaction() as db:
            db.execute("UPDATE stages SET state='awaiting_review',accepted_revision=NULL WHERE project_id=? AND id='video_production'", (self.pid,))
        (Path(self.temp.name) / "fixture.mp4").write_bytes(b"does not alter registered copy")
        content = self.core.project(self.pid)["stages"][-1]["content"]
        asset = self.core.asset(self.pid, content["video_asset_id"])
        Path(asset["absolute_path"]).write_bytes(b"corrupt registered copy")
        result = self.core.finalize_deliveries()
        self.assertEqual(result["adopted"], [])
        self.assertEqual(result["skipped"][0]["code"], "ASSET_CORRUPT")
        self.assertIsNone(self.core.project(self.pid)["stages"][-1]["accepted_revision"])

    def test_scene_feedback_fences_other_scene_edits(self):
        revision = self.video()
        self.change(revision, "scene", "s1")
        task = self.core.claim(self.pid, "shot_script")
        bad = copy.deepcopy(self.shots)
        bad["scenes"][1]["title"] = "Unauthorized other-scene change"
        with self.assertRaises(DomainError) as caught:
            self.core.submit(task["execution_id"], bad)
        self.assertEqual(caught.exception.code, "CHANGE_SCOPE_CONFLICT")
        good = copy.deepcopy(self.shots)
        good["scenes"][0]["title"] = "Requested change"
        self.core.submit(task["execution_id"], good)

    def test_invalid_scope_scene_and_stale_binding_rollback(self):
        revision = self.video()
        for kwargs in ({"scope": "bad"}, {"scope": "scene", "scene_id": "missing"}):
            with self.assertRaises(DomainError):
                self.change(revision, **kwargs)
        self.host.bind(self.pid, "fake", env={"thread": "other-thread"})
        with self.assertRaises(DomainError) as caught:
            self.change(revision)
        self.assertEqual(caught.exception.code, "BINDING_CHANGED")
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "completed")

    def test_stale_pending_change_never_targets_new_binding(self):
        result = self.change(self.video(), "story")
        self.host.bind(self.pid, "fake", env={"thread": "new-thread"})
        self.assertEqual(self.host.dispatch(result["delivery"]["id"])["state"], "superseded")
        self.assertEqual(self.adapter.calls, [])

    def test_codex_open_uses_only_embedded_panel(self):
        binding = self.core.bind_host(self.pid, "codex", "codex-thread", "local", {"target_thread": "codex-thread"})
        with (
            patch("demovideo_maker.workbench.existing", return_value={"origin": "http://127.0.0.1:42", "pid": 1, "token": "test"}),
            patch("demovideo_maker.hosts.HostService.bind", return_value={"client": "codex", "state": "ready", "binding": binding}),
            patch("demovideo_maker.hosts.CodexAdapter.open_review", return_value={"state": "sent"}) as opened,
            patch("demovideo_maker.workbench.webbrowser.open") as external,
        ):
            result = open_workbench(self.core, self.pid, "shot_script", theme="dark")
            external.assert_not_called()
            opened.assert_called_once()
            self.assertIn("theme=dark", result["url"])

    def test_unavailable_codex_never_launches_external_browser(self):
        with (
            patch("demovideo_maker.workbench.existing", return_value={"origin": "http://127.0.0.1:42", "pid": 1, "token": "test"}),
            patch("demovideo_maker.hosts.HostService.bind", return_value={"client": "codex", "state": "unavailable"}),
            patch("demovideo_maker.workbench.webbrowser.open") as external,
        ):
            result = open_workbench(self.core, self.pid)
            external.assert_not_called()
            self.assertEqual(result["presentation"]["state"], "unavailable")

    def test_old_live_service_requires_explicit_restart_without_rebinding(self):
        with patch("demovideo_maker.workbench.existing", return_value={"review_protocol": 0}):
            with self.assertRaises(DomainError) as caught:
                open_workbench(self.core, self.pid, launch=False, client="manual")
        self.assertEqual(caught.exception.code, "WORKBENCH_RESTART_REQUIRED")
        self.assertEqual(self.core.project(self.pid)["host_binding"]["id"], self.binding["id"])

    def test_reuse_ack_skips_native_panel_opener(self):
        with (
            patch("demovideo_maker.workbench.existing",return_value={"origin":"http://127.0.0.1:42","pid":1,"token":"test"}),
            patch("demovideo_maker.hosts.HostService.bind",return_value={"client":"codex","state":"ready"}),
            patch("demovideo_maker.workbench.reuse_review",return_value=True),
            patch("demovideo_maker.hosts.CodexAdapter.open_review") as opened,
        ):
            result=open_workbench(self.core,self.pid,"shot_script")
        opened.assert_not_called()
        self.assertTrue(result["presentation"]["reused"])


if __name__ == "__main__":
    unittest.main()
