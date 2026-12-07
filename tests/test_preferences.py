"""Tests for global user preferences, CLI integration, and MCP Apps display_mode learning."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError
from demovideo_maker.mcp_server import MCPServer
from demovideo_maker.preferences import get_preferences, update_preferences
from test_workflow import ANALYSIS, SHOTS, STORY


def run_cli(*args):
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run(
        [sys.executable, "-m", "demovideo_maker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    return proc.returncode, json.loads(proc.stdout)


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.core = Core(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_preferences_store_validation_and_clear(self):
        initial = get_preferences(self.core)
        self.assertEqual(initial, {"default_mode": None, "preferred_display_mode": None, "initialized": False})

        updated = update_preferences(self.core, default_mode="automatic", preferred_display_mode="inline")
        self.assertEqual(updated, {"default_mode": "automatic", "preferred_display_mode": "inline", "initialized": True})
        self.assertEqual(get_preferences(Core(self.root)), updated)

        cleared = update_preferences(self.core, default_mode=None)
        self.assertEqual(cleared, {"default_mode": None, "preferred_display_mode": "inline", "initialized": True})

        with self.assertRaises(DomainError):
            update_preferences(self.core, default_mode="invalid")
        with self.assertRaises(DomainError):
            update_preferences(self.core, preferred_display_mode="pip")

    def test_cli_preferences_and_project_create_inherits_default_mode(self):
        rc, shown = run_cli("--data-dir", str(self.root), "preferences", "show")
        self.assertEqual(rc, 0)
        self.assertEqual(shown["data"], {"default_mode": None, "preferred_display_mode": None, "initialized": False})

        rc, updated = run_cli(
            "--data-dir", str(self.root), "preferences", "set",
            "--default-mode", "automatic",
            "--display-mode", "inline",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(updated["data"]["default_mode"], "automatic")
        self.assertEqual(updated["data"]["preferred_display_mode"], "inline")

        # Omitting --mode inherits automatic
        rc, created = run_cli(
            "--data-dir", str(self.root), "project", "create",
            "--name", "Auto Pref", "--brief", "Test automatic default",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(Core(self.root).project(created["data"]["project_id"])["mode"], "automatic")

        # Explicit --mode overrides saved preference
        rc, explicit = run_cli(
            "--data-dir", str(self.root), "project", "create",
            "--name", "Explicit Interactive", "--brief", "Override",
            "--mode", "interactive",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(Core(self.root).project(explicit["data"]["project_id"])["mode"], "interactive")

    def test_mcp_confirm_and_request_change_learn_display_mode_and_gate_auto_fullscreen(self):
        server = MCPServer(self.core)
        pid1 = self.core.create("Proj 1", "Demo 1", str(self.root))["project_id"]

        # Unset preference allows one-time auto_fullscreen
        opened1 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid1}},
        })["result"]["structuredContent"]
        self.assertTrue(opened1["auto_fullscreen"])

        # Submit and confirm stage 1 in inline mode -> learns preferred_display_mode = "inline"
        task = self.core.claim(pid1, "product_analysis")
        rev = self.core.submit(task["execution_id"], ANALYSIS)["revision"]
        confirmed = server.handle_request({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_stage",
                "arguments": {
                    "project_id": pid1,
                    "stage": "product_analysis",
                    "revision": rev,
                    "display_mode": "inline",
                },
            },
        })["result"]
        self.assertFalse(confirmed.get("isError"))
        self.assertEqual(get_preferences(self.core)["preferred_display_mode"], "inline")

        # A brand-new project must NOT auto-fullscreen when preferred_display_mode == "inline"
        pid2 = self.core.create("Proj 2", "Demo 2", str(self.root))["project_id"]
        opened2 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid2}},
        })["result"]["structuredContent"]
        self.assertFalse(opened2["auto_fullscreen"])

        claimed2 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "dvm_get_project",
                "arguments": {"project_id": pid2, "claim_auto_fullscreen": True},
            },
        })["result"]["structuredContent"]
        self.assertFalse(claimed2["auto_fullscreen_granted"])

        # Advancing pid1 to video_production and submitting a change in fullscreen switches preference back
        for stage_id, content in (("story_design", STORY), ("shot_script", SHOTS)):
            t = self.core.claim(pid1, stage_id)
            r = self.core.submit(t["execution_id"], content)["revision"]
            self.core.confirm(pid1, stage_id, r)
        clip = self.root / "clip.mp4"
        clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
        clip_asset = self.core.register_asset(
            pid1, str(clip), "video", "clip",
            metadata={"verified_media": True, "duration_seconds": 3.0},
        )
        recipe = self.root / "recipe.json"
        recipe.write_text('{"clips": []}', encoding="utf-8")
        source_asset = self.core.register_asset(pid1, str(recipe), "source", "recipe")
        t_mat = self.core.claim(pid1, "material_preparation")
        r_mat = self.core.submit(
            t_mat["execution_id"],
            {"materials": [{"scene_id": "s1", "asset_id": clip_asset["id"]}], "report": "ok"},
        )["revision"]
        self.core.confirm(pid1, "material_preparation", r_mat)
        t_vid = self.core.claim(pid1, "video_production")
        r_vid = self.core.submit(
            t_vid["execution_id"],
            {"video_asset_id": clip_asset["id"], "source_asset_ids": [source_asset["id"]], "rebuild_instructions": "demo"},
        )["revision"]

        changed = server.handle_request({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "dvm_request_change",
                "arguments": {
                    "project_id": pid1,
                    "revision": r_vid,
                    "feedback": "调整转场节奏",
                    "scope": "video",
                    "request_id": "req-change-fs",
                    "display_mode": "fullscreen",
                },
            },
        })["result"]
        self.assertFalse(changed.get("isError"))
        self.assertEqual(get_preferences(self.core)["preferred_display_mode"], "fullscreen")

        # Now pid2 (still unclaimed) is eligible for auto_fullscreen again
        opened2_again = server.handle_request({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid2}},
        })["result"]["structuredContent"]
        self.assertTrue(opened2_again["auto_fullscreen"])

    def test_web_index_and_js_have_updated_theme_labels_and_no_settings_panel(self):
        pkg = Path(__file__).resolve().parents[1] / "src" / "demovideo_maker" / "web"
        index_html = (pkg / "index.html").read_text(encoding="utf-8")
        web_js = (pkg / "app.js").read_text(encoding="utf-8")
        self.assertIn('<option value="auto">Style</option><option value="light">Light</option><option value="dark">Dark</option>', index_html)
        self.assertNotIn("制作设置", web_js)
        self.assertNotIn("renderSettings", web_js)


if __name__ == "__main__":
    unittest.main()
