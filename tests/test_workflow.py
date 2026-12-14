import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError


ANALYSIS = {"product_name": "Counter", "summary": "A real counter app.", "features": [
    {"id": "f1", "title": "Increment", "description": "Click to increment.", "evidence": ["Observed the number change."]}],
    "selected_ids": ["f1"], "presentation_mode": "feature", "selection_rationale": "Core mechanism.",
    "presentation_rationale": "One independent ability.", "product_users": ["Counter users"],
    "audiences": ["Potential customers"], "communication_goal": "Explain the core counter mechanism."}
SELECTION = {"features": ANALYSIS["features"], "selected_ids": ["f1"], "presentation_mode": "feature",
             "selection_rationale": "Core mechanism.", "presentation_rationale": "One independent ability."}
STORY = {"story_title": "A counter", "story": "Click and see the number change.",
         "outline": [{"id": "step1", "title": "Increment"}]}
SHOTS = {"title": "Counter demo", "scenes": [{"id": "s1", "title": "Increment",
         "visual_description": "The count changes from 0 to 1.", "duration_seconds": 1,
         "narration": "See the number change.", "caption": "One click"}]}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(Path(self.temp.name) / "data")
        self.pid = self.core.create("Counter", "Make a video", mode="interactive")["project_id"]

    def assertCode(self, code, function, *args, **kwargs):
        with self.assertRaises(DomainError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def submit(self, stage="product_analysis", content=None):
        task = self.core.claim(self.pid, stage)
        return self.core.submit(task["execution_id"], content or copy.deepcopy(ANALYSIS))

    def accept(self, stage, content):
        result = self.submit(stage, content)
        self.core.confirm(self.pid, stage, result["revision"])
        return result["revision"]

    def test_create_idempotent(self):
        first = self.core.create("A", "B", request_id="request-1")
        second = self.core.create("A", "B", request_id="request-1")
        self.assertEqual(first["project_id"], second["project_id"])
        self.assertTrue(second["reused"])
        self.assertCode("IDEMPOTENCY_CONFLICT", self.core.create, "A", "C", request_id="request-1")

    def test_cli_style_resume_needs_no_web(self):
        result = self.submit()
        resumed = Core(self.core.root)
        self.assertEqual(resumed.next_action(self.pid)["next_action"], "review")
        resumed.confirm(self.pid, "product_analysis", result["revision"])
        self.assertEqual(Core(self.core.root).next_action(self.pid)["stage"], "story_design")

    def test_cannot_skip_dependencies(self):
        self.assertCode("STAGE_NOT_READY", self.core.claim, self.pid, "shot_script")

    def test_execution_exclusive(self):
        self.core.claim(self.pid, "product_analysis")
        self.assertCode("STAGE_NOT_READY", self.core.claim, self.pid, "product_analysis")

    def test_concurrent_claim_only_one_wins(self):
        outcomes = []
        def claim():
            try:
                Core(self.core.root).claim(self.pid, "product_analysis")
                outcomes.append("won")
            except DomainError:
                outcomes.append("lost")
        threads = [threading.Thread(target=claim) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual(outcomes, ["won", "lost"])

    def test_submit_retry_is_idempotent(self):
        task = self.core.claim(self.pid, "product_analysis")
        first = self.core.submit(task["execution_id"], ANALYSIS)
        second = self.core.submit(task["execution_id"], ANALYSIS)
        self.assertEqual(first["revision"], second["revision"])
        self.assertTrue(second["reused"])
        self.assertCode("IDEMPOTENCY_CONFLICT", self.core.submit, task["execution_id"], {**ANALYSIS, "summary": "Other"})

    def test_save_is_not_confirm(self):
        result = self.submit()
        edit = self.core.edit(self.pid, "product_analysis", result["revision"], {**ANALYSIS, "summary": "User correction"})
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "review")
        self.assertCode("REVIEW_SUPERSEDED", self.core.confirm, self.pid, "product_analysis", result["revision"])
        self.core.confirm(self.pid, "product_analysis", edit["revision"])
        task = self.core.claim(self.pid, "story_design")
        self.assertEqual(task["artifacts"]["product_analysis"]["summary"], "User correction")

    def test_stale_edit_conflicts(self):
        result = self.submit()
        self.core.edit(self.pid, "product_analysis", result["revision"], ANALYSIS)
        self.assertCode("REVISION_CONFLICT", self.core.edit, self.pid, "product_analysis", result["revision"], ANALYSIS)

    def test_draft_can_be_incomplete_but_cannot_be_confirmed(self):
        result = self.submit()
        edit = self.core.edit(self.pid, "product_analysis", result["revision"], {**ANALYSIS, "summary": ""})
        self.assertCode("INVALID_ARTIFACT", self.core.confirm, self.pid, "product_analysis", edit["revision"])

    def test_invalid_submit_stays_running_and_can_be_repaired(self):
        task = self.core.claim(self.pid, "product_analysis")
        self.assertCode("INVALID_ARTIFACT", self.core.submit, task["execution_id"], {})
        self.core.submit(task["execution_id"], ANALYSIS)

    def test_duplicate_ids_rejected(self):
        task = self.core.claim(self.pid, "product_analysis")
        bad = {**ANALYSIS, "features": ANALYSIS["features"] * 2}
        self.assertCode("INVALID_ARTIFACT", self.core.submit, task["execution_id"], bad)

    def test_upstream_edit_fences_old_execution_and_retains_history(self):
        old = self.accept("product_analysis", ANALYSIS)
        task = self.core.claim(self.pid, "story_design")
        self.core.edit(self.pid, "product_analysis", old, {**ANALYSIS, "summary": "Changed"})
        self.assertCode("STALE_EXECUTION", self.core.submit, task["execution_id"], STORY)
        self.assertEqual(self.core.revision(self.pid, old)["content"], ANALYSIS)

    def test_downstream_invalidated_without_deleting_old_revision(self):
        first = self.accept("product_analysis", ANALYSIS)
        selected = self.accept("story_design", STORY)
        self.core.edit(self.pid, "product_analysis", first, ANALYSIS)
        s = self.core.project(self.pid)["stages"][1]
        self.assertEqual(s["state"], "locked")
        self.assertTrue(s["stale"])
        self.assertEqual(s["revision"], selected)

    def test_regeneration_retains_feedback_and_previous_output(self):
        first = self.submit()["revision"]
        self.core.regenerate(self.pid, "product_analysis", first, "Investigate another workflow")
        task = self.core.claim(self.pid, "product_analysis")
        self.assertIn("Investigate another workflow", task["requested_change"])
        self.assertEqual(task["previous_output"], ANALYSIS)

    def test_expired_execution_cannot_publish(self):
        task = self.core.claim(self.pid, "product_analysis")
        with self.core.transaction() as db:
            db.execute("UPDATE stages SET lease_until=? WHERE execution_id=?", (time.time()-1, task["execution_id"]))
        self.assertCode("STALE_EXECUTION", self.core.submit, task["execution_id"], ANALYSIS)
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "execute")
        self.assertIn("side effects", self.core.next_action(self.pid)["warning"])

    def test_heartbeat_and_fail(self):
        task = self.core.claim(self.pid, "product_analysis")
        self.core.execution(task["execution_id"])
        self.core.execution(task["execution_id"], "fail", "Need user login")
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "execute")
        self.assertIn("login", self.core.next_action(self.pid)["warning"])

    def test_explicit_recovery_fences_the_former_executor(self):
        task = self.core.claim(self.pid, "product_analysis")
        self.core.recover(self.pid, "product_analysis", "Machine restarted; checked that no external write occurred.")
        self.assertCode("STALE_EXECUTION", self.core.submit, task["execution_id"], ANALYSIS)
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "execute")

    def test_pause_resume_cancel(self):
        self.core.control(self.pid, "pause")
        self.assertCode("PROJECT_STOPPED", self.core.claim, self.pid, "product_analysis")
        self.core.control(self.pid, "resume")
        task = self.core.claim(self.pid, "product_analysis")
        self.core.control(self.pid, "cancel")
        self.assertCode("PROJECT_STOPPED", self.core.submit, task["execution_id"], ANALYSIS)
        self.assertCode("PROJECT_STOPPED", self.core.control, self.pid, "resume")

    def test_direct_update_project_blocks_mode_change_and_allows_same_mode_brief_update(self):
        self.assertCode(
            "MODE_CHANGE_REQUIRES_CONFIRMATION",
            self.core.update_project,
            self.pid,
            1,
            "Make a video",
            "automatic",
        )
        self.core.update_project(self.pid, 1, "Updated brief", "interactive")
        proj = self.core.project(self.pid)
        self.assertEqual(proj["version"], 2)
        self.assertEqual(proj["brief"], "Updated brief")
        self.assertEqual(proj["mode"], "interactive")
        self.assertCode("REVISION_CONFLICT", self.core.update_project, self.pid, 1, "Stale brief", "interactive")

    def test_mode_change_does_not_invalidate_pending_review(self):
        first = self.submit()["revision"]
        req = self.core.request_project_mode_change(self.pid, "automatic", "User requested one-click")
        self.assertEqual(req["from_mode"], "interactive")
        self.assertEqual(req["target_mode"], "automatic")
        self.assertEqual(req["base_version"], 1)
        confirmed = self.core.confirm_project_mode_change(self.pid, req["request_id"], "automatic", 1)
        self.assertEqual(confirmed["mode"], "automatic")
        self.assertEqual(confirmed["version"], 2)
        # Replaying the same request is rejected
        self.assertCode(
            "REQUEST_ALREADY_USED",
            self.core.confirm_project_mode_change,
            self.pid,
            req["request_id"],
            "automatic",
            1,
        )
        # Existing awaiting_review stage is NOT auto-confirmed
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "review")
        self.core.confirm(self.pid, "product_analysis", first)
        self.submit("story_design", STORY)
        self.assertEqual(self.core.next_action(self.pid)["stage"], "shot_script")
        # Bidirectional switch back to interactive also requires fresh request bound to current version
        req_back = self.core.request_project_mode_change(self.pid, "interactive", "Switch back to review")
        self.assertCode(
            "REVISION_CONFLICT",
            self.core.confirm_project_mode_change,
            self.pid,
            req_back["request_id"],
            "interactive",
            1,
        )
        other = self.core.create("Other", "Other")["project_id"]
        self.assertCode(
            "INVALID_INPUT",
            self.core.confirm_project_mode_change,
            other,
            req_back["request_id"],
            "interactive",
            2,
        )
        back = self.core.confirm_project_mode_change(self.pid, req_back["request_id"], "interactive", 2)
        self.assertEqual(back["mode"], "interactive")
        self.assertEqual(back["version"], 3)

    def test_pending_mode_change_blocks_execution_and_keep_consumes_request(self):
        # Original project created in automatic mode; user wants interactive step-by-step review
        auto_pid = self.core.create("AutoApp", "Demo", mode="automatic")["project_id"]
        req1 = self.core.request_project_mode_change(auto_pid, "interactive", "User wants step-by-step review")
        # While pending, next_action is confirm_mode_change and claim is blocked (prevents autopilot auto-run)
        nxt = self.core.next_action(auto_pid)
        self.assertEqual(nxt["next_action"], "confirm_mode_change")
        self.assertEqual(nxt["pending_mode_change"]["request_id"], req1["request_id"])
        self.assertCode("MODE_CHANGE_PENDING", self.core.claim, auto_pid, "product_analysis")

        # If the card was lost, re-requesting supersedes req1 and issues a fresh clickable card (no deadlock)
        req2 = self.core.request_project_mode_change(auto_pid, "interactive", "Reopen mode card")
        self.assertNotEqual(req2["request_id"], req1["request_id"])
        self.assertEqual(self.core.project(auto_pid)["pending_mode_change"]["request_id"], req2["request_id"])
        self.assertCode(
            "REQUEST_ALREADY_USED",
            self.core.confirm_project_mode_change,
            auto_pid,
            req1["request_id"],
            "interactive",
            1,
        )

        # Clicking "Keep current mode" consumes req2 on the server without changing mode or version
        kept = self.core.confirm_project_mode_change(auto_pid, req2["request_id"], "interactive", 1, decision="keep")
        self.assertEqual(kept["decision"], "keep")
        self.assertEqual(kept["mode"], "automatic")
        self.assertEqual(kept["version"], 1)
        self.assertIsNone(self.core.project(auto_pid)["pending_mode_change"])
        # Old card cannot switch on remount/replay
        self.assertCode(
            "REQUEST_ALREADY_USED",
            self.core.confirm_project_mode_change,
            auto_pid,
            req2["request_id"],
            "interactive",
            1,
            decision="switch",
        )
        # Execution is now unblocked
        self.assertEqual(self.core.next_action(auto_pid)["next_action"], "execute")
        claimed = self.core.claim(auto_pid, "product_analysis")
        self.assertEqual(claimed["stage"], "product_analysis")

    def test_new_brief_invalidates_old_execution(self):
        task = self.core.claim(self.pid, "product_analysis")
        self.core.update_project(self.pid, 1, "Different video", "interactive")
        self.assertCode("STALE_EXECUTION", self.core.submit, task["execution_id"], ANALYSIS)

    def test_bad_selection_rejected(self):
        task = self.core.claim(self.pid, "product_analysis")
        self.assertCode("INVALID_ARTIFACT", self.core.submit, task["execution_id"], {**ANALYSIS, "selected_ids": ["missing"]})

    def test_scenario_requires_selected_candidate(self):
        self.accept("product_analysis", {**ANALYSIS, "presentation_mode": "scenario"})
        task = self.core.claim(self.pid, "story_design")
        self.assertCode("INVALID_ARTIFACT", self.core.submit, task["execution_id"], STORY)

    def test_automatic_workflow_and_asset_integrity(self):
        req = self.core.request_project_mode_change(self.pid, "automatic")
        self.core.confirm_project_mode_change(self.pid, req["request_id"], "automatic", req["base_version"])
        for stage, content in [("product_analysis", ANALYSIS), ("story_design", STORY), ("shot_script", SHOTS)]:
            self.submit(stage, content)
        image = Path(self.temp.name) / "test.png"
        image.write_bytes(b"not used as real media in this unit test")
        asset = self.core.register_asset(self.pid, image, "image")
        self.submit("material_preparation", {"materials": [{"scene_id": "s1", "asset_id": asset["id"]}], "report": "Test mapping"})
        task = self.core.claim(self.pid, "video_production")
        self.assertCode("INVALID_ARTIFACT", self.core.submit, task["execution_id"], {"video_asset_id": asset["id"], "source_asset_ids": [asset["id"]], "rebuild_instructions": "Test"})
        Path(asset["absolute_path"]).write_bytes(b"changed")
        self.assertCode("ASSET_CORRUPT", self.core.asset, self.pid, asset["id"], verify=True)

    def test_cross_project_asset_and_revision_rejected(self):
        other = self.core.create("Other", "Other")["project_id"]
        result = self.submit()
        self.assertCode("NOT_FOUND", self.core.revision, other, result["revision"])
        path = Path(self.temp.name) / "file.txt"
        path.write_text("Source")
        asset = self.core.register_asset(self.pid, path, "source")
        self.assertCode("NOT_FOUND", self.core.asset, other, asset["id"])


if __name__ == "__main__":
    unittest.main()
