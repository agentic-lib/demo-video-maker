import json
import os
from pathlib import Path
import unittest
import zipfile

from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError
from demovideo_maker.media import capture, export_project, inspect, process_material, render
from test_workflow import ANALYSIS, SELECTION, SHOTS, STORY


@unittest.skipUnless(os.environ.get("DVM_INTEGRATION_HOME"), "Set DVM_INTEGRATION_HOME to a test data root initialized with capture and media.")
class MediaIntegrationTests(unittest.TestCase):
    def test_real_capture_process_render_and_export(self):
        core = Core(os.environ["DVM_INTEGRATION_HOME"])
        pid = core.create("Counter integration", "Record the real fixture and render a smoke-test video.", mode="automatic")["project_id"]
        for stage, content in [("product_analysis", ANALYSIS), ("story_design", STORY), ("shot_script", SHOTS)]:
            task = core.claim(pid, stage)
            core.submit(task["execution_id"], content)
        recording = capture(core, pid, Path(__file__).parent / "fixtures" / "capture_counter.py", width=640, height=480)
        self.assertTrue(Path(recording["video"]["absolute_path"]).is_file())
        manifest = json.loads(Path(recording["manifest"]["absolute_path"]).read_text(encoding="utf-8"))
        self.assertFalse(manifest["partial"])
        self.assertTrue(any(event["type"] == "click" for event in manifest["events"]))
        material = process_material(core, pid, {"source_asset_id": recording["video"]["id"], "start": 0.1,
            "duration": 0.6, "width": 640, "height": 480, "fps": 30})
        task = core.claim(pid, "material_preparation")
        core.submit(task["execution_id"], {"materials": [{"scene_id": "s1", "asset_id": material["video"]["id"]}],
            "report": "Actual fixture click captured. Short smoke-test cut, not a finished promotional video.",
            "source_asset_ids": [recording["source"]["id"], recording["manifest"]["id"], material["source"]["id"]]})
        final = render(core, pid, {"width": 640, "height": 480, "fps": 30,
                                 "clips": [{"asset_id": material["video"]["id"], "duration": 0.4}]})
        self.assertTrue(final["video"]["metadata"]["verified_media"])
        task = core.claim(pid, "video_production")
        submitted = core.submit(task["execution_id"], {"video_asset_id": final["video"]["id"],
            "source_asset_ids": [final["source"]["id"]], "rebuild_instructions": "Run video render with the registered timeline, mapping asset IDs using manifest.json."})
        self.assertEqual(core.next_action(pid)["next_action"], "completed")
        binding = core.bind_host(pid, "fake", "export-test", "local", {"secret": "private-context"})
        approved = core.confirm(pid, "video_production", submitted["revision"],
            binding_id=binding["id"], continue_in_host=True)
        self.assertIsNone(approved["delivery"], "Completed video must not restart the host")
        destination = core.root / "integration-exports" / (pid + ".zip")
        export_project(core, pid, destination)
        with zipfile.ZipFile(destination) as archive:
            self.assertIn("video.mp4", archive.namelist())
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(len(manifest["stages"]), 5)
            self.assertNotIn("private-context", archive.read("manifest.json").decode("utf-8"))
            self.assertFalse(any("cookie" in name.lower() or "profile" in name.lower() for name in archive.namelist()))
        # A long requested cut must not silently freeze or loop source footage.
        with self.assertRaises(DomainError) as caught:
            render(core, pid, {"clips": [{"asset_id": material["video"]["id"], "duration": 20}]})
        self.assertEqual(caught.exception.code, "MATERIAL_TOO_SHORT")


if __name__ == "__main__":
    unittest.main()
