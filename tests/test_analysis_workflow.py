import tempfile
import unittest
from unittest.mock import patch

from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError
from demovideo_maker.workbench import open_workbench
from test_workflow import ANALYSIS, SELECTION, STORY


class AnalysisWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(self.temp.name)

    def assertCode(self, code, fn, *args, **kwargs):
        with self.assertRaises(DomainError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def create(self, source="", mode="interactive"):
        return self.core.create("Product", "Explain the product", source=source, mode=mode)["project_id"]

    def test_combined_analysis_has_one_review_and_goes_to_story(self):
        pid = self.create()
        project = self.core.project(pid)
        self.assertEqual([s["id"] for s in project["stages"]],
            ["product_analysis", "story_design", "shot_script", "material_preparation", "video_production"])
        schema = project["stages"][0]["schema"]
        self.assertTrue({"features", "selected_ids", "audiences", "product_users", "communication_goal",
                         "presentation_mode"}.issubset(schema["required"]))
        task = self.core.claim(pid, "product_analysis")
        result = self.core.submit(task["execution_id"], ANALYSIS)
        self.assertEqual(self.core.next_action(pid)["next_action"], "review")
        changed = {**ANALYSIS, "audiences": ["Investors"], "communication_goal": "Explain market value"}
        approved = self.core.confirm(pid, "product_analysis", result["revision"], changed)
        self.assertEqual(approved["next"]["stage"], "story_design")
        self.assertEqual(self.core.claim(pid, "story_design")["artifacts"]["product_analysis"], changed)
        self.assertCode("UNKNOWN_STAGE", self.core.claim, pid, "feature_selection")

    def test_target_and_audience_are_not_optional(self):
        for field, value in [("audiences", []), ("product_users", []), ("communication_goal", "")]:
            with self.subTest(field=field):
                pid = self.create()
                task = self.core.claim(pid, "product_analysis")
                self.assertCode("INVALID_ARTIFACT", self.core.submit, task["execution_id"], {**ANALYSIS, field: value})

    def test_web_url_requires_inspection_before_claim(self):
        pid = self.create("https://product.example/app")
        self.assertEqual(self.core.next_action(pid)["next_action"], "inspect_source")
        self.assertCode("SOURCE_NOT_READY", self.core.claim, pid, "product_analysis")
        self.assertCode("INVALID_INPUT", self.core.report_source_access, pid, "ready", "", "")
        result = self.core.report_source_access(pid, "ready", "visible-browser/tab-1", "Public product UI is accessible")
        self.assertEqual(result["next_action"], "execute")
        self.assertEqual(self.core.claim(pid, "product_analysis")["source"], "https://product.example/app")

    def test_login_wait_survives_restart_until_verified(self):
        pid = self.create("https://product.example/private")
        self.core.report_source_access(pid, "login_required", "visible-browser/tab-2", "Redirected to sign-in; product blocked")
        resumed = Core(self.temp.name)
        action = resumed.next_action(pid)
        self.assertEqual(action["next_action"], "await_login")
        self.assertEqual(action["source_access"]["browser_ref"], "visible-browser/tab-2")
        self.assertCode("SOURCE_NOT_READY", resumed.claim, pid, "product_analysis")
        resumed.report_source_access(pid, "ready", "visible-browser/tab-2", "User completed login; actual product dashboard observed")
        self.assertEqual(resumed.next_action(pid)["next_action"], "execute")
        resumed.claim(pid, "product_analysis")

    def test_automatic_mode_does_not_skip_login(self):
        pid = self.create("http://localhost:8080/private", "automatic")
        self.assertEqual(self.core.next_action(pid)["next_action"], "inspect_source")
        self.core.report_source_access(pid, "login_required", "visible-browser/tab-3", "Login is needed")
        self.assertEqual(self.core.next_action(pid)["next_action"], "await_login")
        self.assertCode("SOURCE_NOT_READY", self.core.claim, pid, "product_analysis")

    def test_local_source_has_no_browser_gate(self):
        pid = self.create("C:/local/project")
        self.assertEqual(self.core.next_action(pid)["next_action"], "execute")
        self.assertIsNone(self.core.project(pid)["source_access"])
        self.assertCode("SOURCE_NOT_WEB", self.core.report_source_access, pid, "ready", "tab", "Observed")

    def test_source_report_respects_pause_and_running_execution(self):
        pid = self.create("https://product.example")
        self.core.control(pid, "pause")
        self.assertCode("PROJECT_STOPPED", self.core.report_source_access, pid, "ready", "tab", "Observed")
        self.core.control(pid, "resume")
        self.core.report_source_access(pid, "ready", "tab", "Observed")
        self.core.claim(pid, "product_analysis")
        self.assertCode("STAGE_NOT_READY", self.core.report_source_access, pid, "login_required", "tab", "Expired")

    def test_legacy_project_keeps_original_contract_and_history(self):
        # Construct a v1 database fixture in an isolated test root, not a migration.
        pid = self.create()
        with self.core.transaction() as db:
            db.execute("UPDATE projects SET workflow_version=1 WHERE id=?", (pid,))
            db.execute("UPDATE stages SET ordinal=ordinal+1 WHERE project_id=? AND ordinal>=1", (pid,))
            db.execute("INSERT INTO stages(project_id,id,ordinal,state) VALUES(?,?,?,?)", (pid, "feature_selection", 1, "locked"))
        original = {k: ANALYSIS[k] for k in ("product_name", "summary", "features")}
        task = self.core.claim(pid, "product_analysis")
        revision = self.core.submit(task["execution_id"], original)["revision"]
        self.core.confirm(pid, "product_analysis", revision)
        self.assertEqual(self.core.next_action(pid)["stage"], "feature_selection")
        task = self.core.claim(pid, "feature_selection")
        selected = self.core.submit(task["execution_id"], SELECTION)["revision"]
        self.core.confirm(pid, "feature_selection", selected)
        self.assertEqual(Core(self.temp.name).revision(pid, revision)["content"], original)
        self.assertEqual(len(self.core.project(pid)["stages"]), 6)
        with patch("demovideo_maker.workbench.existing", return_value={"origin": "http://127.0.0.1:1", "pid": 123, "token": "test"}):
            result = open_workbench(self.core, pid, "feature_selection", launch=False, client="manual")
        self.assertIn("?stage=feature_selection", result["url"])
        self.assertEqual(self.core.claim(pid, "story_design")["artifacts"]["feature_selection"], SELECTION)


if __name__ == "__main__":
    unittest.main()
