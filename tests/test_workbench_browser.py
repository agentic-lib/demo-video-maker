"""Opt-in Chromium interaction tests for the four-step workbench."""
import os
import struct
import zlib
from pathlib import Path
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from demovideo_maker.core import Core
from demovideo_maker.hosts import HostService
from demovideo_maker.workbench import WorkbenchServer, existing, open_workbench, stop, reuse_review
from test_host_integration import FakeAdapter
from test_workflow import ANALYSIS, SHOTS, STORY


class WorkbenchLifecycleTests(unittest.TestCase):
    def test_on_demand_start_reuse_stop_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            pid = core.create("Lifecycle", "A video")["project_id"]
            try:
                first = open_workbench(core, pid, launch=False, client="manual")
                self.assertIn("#token=", first["url"])
                second = open_workbench(core, pid, launch=False, client="manual")
                self.assertEqual(first["pid"], second["pid"])
                stop(core)
                self.assertIsNone(existing(core))
                self.assertEqual(Core(directory).next_action(pid)["next_action"], "execute")
                restarted = open_workbench(core, pid, launch=False, client="manual")
                self.assertNotEqual(first["url"], restarted["url"])
            finally:
                stop(core)


@unittest.skipUnless(os.environ.get("DVM_BROWSER_TEST"), "Requires opt-in Playwright tests")
class WorkbenchBrowserTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.temp = tempfile.TemporaryDirectory()
        self.core = Core(self.temp.name)
        self.pid = self.core.create("紧凑演示工作台", "A demonstration")["project_id"]
        self.adapter = FakeAdapter(self.core)
        self.host = HostService(self.core, {"fake": self.adapter})
        self.host.bind(self.pid, "fake", env={"thread": "browser-test-thread"})
        self.server = WorkbenchServer(self.core, host_service=self.host)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch()
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 1000})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.browser.close()
        self.pw.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()
        self.assertEqual(self.errors, [])

    def submit(self, name, content, accept=False):
        task = self.core.claim(self.pid, name)
        result = self.core.submit(task["execution_id"], content)
        if accept:
            self.core.confirm(self.pid, name, result["revision"])
        return result["revision"]

    def open(self, stage="product_analysis", theme="light"):
        self.page.goto(self.server.origin + "/projects/" + self.pid + "?stage=" + stage + "&theme=" + theme + "#token=" + self.server.token)

    def through_story(self):
        self.submit("product_analysis", ANALYSIS, True)
        self.submit("story_design", STORY, True)

    def materials(self):
        image = Path(self.temp.name) / "frame.png"
        def chunk(name, data):
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        signature = bytes([137, 80, 78, 71, 13, 10, 26, 10])
        image.write_bytes(signature + chunk(b"IHDR", struct.pack(">IIBBBBB", 320, 180, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((bytes([0]) + bytes([35, 55, 85]) * 320) * 180)) + chunk(b"IEND", b""))
        asset = self.core.register_asset(self.pid, image, "image")
        content = {"materials": [{"scene_id": s["id"], "asset_id": asset["id"]} for s in self.core.project(self.pid)["stages"][2]["content"]["scenes"]], "report": "Synthetic browser test material"}
        self.submit("material_preparation", content)
        return content

    def screenshot(self, name):
        folder = Path(".test-artifacts/ui-v4")
        folder.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(folder / name), full_page=True)

    def test_analysis_compact_hidden_fields_and_single_click_follow(self):
        self.submit("product_analysis", ANALYSIS)
        self.open()
        self.page.locator("#f_features_0_title").fill("用户修改的功能")
        self.assertEqual(self.page.locator(".stage-button").count(), 4)
        self.assertEqual(self.page.locator(".stage-button.current").count(), 1)
        for key in ("id", "evidence", "summary", "audiences", "communication_goal"):
            self.assertEqual(self.page.locator("#f_" + key).count(), 0)
        self.assertFalse(self.page.locator("#confirm").is_disabled())
        self.screenshot("analysis-light.png")
        self.page.locator("#confirm").click()
        self.page.locator("h2").filter(has_text="故事大纲").wait_for()
        self.assertTrue(self.adapter.called.wait(5))
        self.assertEqual(self.adapter.calls[0]["content"]["features"][0]["title"], "用户修改的功能")
        self.assertEqual(self.adapter.calls[0]["content"]["features"][0]["evidence"], ANALYSIS["features"][0]["evidence"])
        self.assertEqual(self.adapter.calls[0]["content"]["summary"], ANALYSIS["summary"])
        self.assertEqual(len(self.adapter.calls), 1)
        self.assertEqual(self.page.locator(".stage-button.done").count(), 1)
        self.submit("story_design", STORY)
        self.page.locator("#f_story").wait_for()
        self.assertEqual(self.page.locator("#f_story").input_value(), STORY["story"])

    def test_scenario_cards_edit_selected_story_and_theme_switch(self):
        self.submit("product_analysis", {**ANALYSIS, "presentation_mode": "scenario"}, True)
        scenarios = [{"id": "c"+str(i), "title": "场景"+str(i), "product_user": "用户"+str(i), "pain": "痛点", "story": "故事"+str(i), "outcome": "结果", "steps": [{"id": "step"+str(i), "title": "步骤"+str(i)}]} for i in range(3)]
        self.submit("story_design", {**STORY, "scenarios": scenarios, "selected_scenario_id": "c0"})
        self.open("story_design", "dark")
        self.page.locator(".scenario-card").first.wait_for()
        self.assertEqual(self.page.locator(".scenario-card").count(), 3)
        self.page.locator(".scenario-card").nth(1).click()
        self.assertEqual(self.page.locator("#f_story").input_value(), "故事1")
        self.assertEqual(self.page.locator("#f_outline_0_title").input_value(), "步骤1")
        self.page.locator("#f_story").fill("修改后的场景故事")
        self.screenshot("story-dark.png")
        self.page.locator("#save").click()
        self.page.get_by_text("草稿已保存，尚未确认。", exact=True).wait_for()
        content = self.core.project(self.pid)["stages"][1]["content"]
        self.assertEqual(content["scenarios"][1]["story"], "修改后的场景故事")
        self.page.locator("#theme").select_option("light")
        self.assertEqual(self.page.locator("html").get_attribute("data-theme"), "light")
        self.page.reload()
        self.page.locator("#f_story").wait_for()
        self.assertEqual(self.page.locator("html").get_attribute("data-theme"), "light")
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_shot_confirm_wait_materials_remake_one_then_video_loading(self):
        self.through_story()
        two_shots = {**SHOTS, "scenes": [SHOTS["scenes"][0], {**SHOTS["scenes"][0], "id": "s2", "title": "Second shot"}]}
        self.submit("shot_script", two_shots)
        self.open("shot_script", "dark")
        self.page.locator("#f_scenes_0_title").wait_for()
        self.assertEqual(self.page.locator("#f_title,#f_audience,#f_logline").count(), 0)
        self.page.locator("#confirm").click()
        self.page.get_by_text("正在根据已确认分镜准备素材，完成后在本页确认进入视频制作。", exact=True).wait_for()
        self.assertEqual(self.core.next_action(self.pid)["stage"], "material_preparation")
        self.assertTrue(self.page.locator("#confirm").is_disabled())
        self.materials()
        self.page.locator("img.preview").wait_for()
        self.assertFalse(self.page.locator("#confirm").is_disabled())
        self.screenshot("shots-dark.png")
        self.page.locator("#f_scenes_0_visual_description").fill("Only this shot changes")
        self.page.locator("#remake-scene").click()
        self.page.get_by_text("正在根据已确认分镜准备素材，完成后在本页确认进入视频制作。", exact=True).wait_for()
        plan = self.core.project(self.pid)["scene_materials"]
        self.assertEqual(plan["pending_scene_ids"], ["s1"])
        self.assertEqual([m["scene_id"] for m in plan["reusable_materials"]], ["s2"])
        self.materials()
        self.page.locator("img.preview").wait_for()
        self.page.locator("#confirm").click()
        self.page.get_by_text("视频制作中，完成后自动展示…", exact=True).wait_for()
        self.assertEqual(self.core.next_action(self.pid)["stage"], "video_production")
        self.assertEqual(self.page.locator(".stage-button.done").count(), 3)

    def test_dirty_draft_and_feedback_survive_polling_conflicts(self):
        revision = self.submit("product_analysis", ANALYSIS)
        self.open()
        self.page.locator("#f_features_0_title").fill("Local unsaved")
        self.core.edit(self.pid, "product_analysis", revision, {**ANALYSIS, "summary": "Changed remotely"})
        self.page.locator("#notice.error").filter(has_text="服务端成果").wait_for()
        self.assertEqual(self.page.locator("#f_features_0_title").input_value(), "Local unsaved")
        self.page.locator("#save").click()
        self.page.locator("#notice.error").filter(has_text="REVISION_CONFLICT").wait_for()
        self.assertEqual(self.page.locator("#f_features_0_title").input_value(), "Local unsaved")
        self.page.once("dialog", lambda d: d.accept())
        self.page.reload()
        self.page.locator("#f_features_0_title").wait_for()

    def test_auto_theme_uses_browser_preference(self):
        self.submit("product_analysis", ANALYSIS)
        self.page.emulate_media(color_scheme="dark")
        self.open(theme="auto")
        self.page.locator("#f_features_0_title").wait_for()
        self.assertEqual(self.page.locator("html").get_attribute("data-theme"), "dark")
        self.page.emulate_media(color_scheme="light")
        self.page.locator("html[data-theme=light]").wait_for(state="attached")

    def test_live_review_reused_and_switches_stage_without_new_tab(self):
        revision=self.submit("product_analysis", ANALYSIS)
        self.open()
        self.page.locator("#f_features_0_title").wait_for()
        binding=self.core.project(self.pid)["host_binding"]["id"]
        self.core.confirm(self.pid,"product_analysis",revision)
        self.submit("story_design",STORY)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(reuse_review,self.server.metadata(),self.pid,binding,"story_design","dark")
            self.page.locator("#f_story").wait_for()
            self.assertTrue(future.result(timeout=5))
        self.assertEqual(len(self.browser.contexts[0].pages),1)
        self.assertIn("stage=story_design",self.page.url)
        self.assertEqual(self.page.locator("html").get_attribute("data-theme"),"dark")

    def test_reuse_preserves_dirty_input(self):
        self.submit("product_analysis",ANALYSIS)
        self.open()
        self.page.locator("#f_features_0_title").fill("Keep this unsaved edit")
        binding=self.core.project(self.pid)["host_binding"]["id"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(reuse_review,self.server.metadata(),self.pid,binding,"product_analysis","auto")
            self.page.get_by_text("Agent 已更新审阅页面；当前未保存输入已保留，保存后切换。",exact=True).wait_for()
            self.assertTrue(future.result(timeout=5))
        self.assertEqual(self.page.locator("#f_features_0_title").input_value(),"Keep this unsaved edit")
        self.page.locator("#save").click()
        self.page.get_by_text("草稿已保存，尚未确认。",exact=True).wait_for()
        self.assertEqual(self.page.locator("#f_features_0_title").input_value(),"Keep this unsaved edit")

    def test_closed_view_and_other_binding_do_not_report_reused(self):
        binding=self.core.project(self.pid)["host_binding"]["id"]
        self.server.touch_review(self.pid,"closed-view",binding)
        self.assertFalse(self.server.reuse_review(self.pid,binding,"story_design","auto",timeout=0.01))
        self.assertFalse(self.server.reuse_review(self.pid,"another-binding","story_design","auto",timeout=0.01))
        self.assertFalse(self.server.reuse_review("another-project",binding,"story_design","auto",timeout=0.01))

    def test_workbench_omits_project_settings_and_uses_style_theme_labels(self):
        self.submit("product_analysis", ANALYSIS)
        self.open()
        self.page.locator("#f_features_0_title").wait_for()
        self.assertEqual(self.page.locator(".project-options").count(), 0)
        labels = self.page.locator("#theme option").all_text_contents()
        self.assertEqual(labels, ["Style", "Light", "Dark"])

    def test_video_preview_scoped_feedback_and_automatic_rewind(self):
        self.through_story()
        self.submit("shot_script", SHOTS, True)
        material = self.materials()
        self.core.confirm(self.pid, "material_preparation", self.core.project(self.pid)["stages"][3]["revision"])
        self.open("video_production", "dark")
        self.page.get_by_text("视频制作中，完成后自动展示…", exact=True).wait_for()
        from demovideo_maker.media import render
        final = render(self.core, self.pid, {"width": 320, "height": 180, "fps": 24,
            "clips": [{"scene_id": "s1", "asset_id": material["materials"][0]["asset_id"], "duration": 0.1},
                      {"scene_id": "s1", "asset_id": material["materials"][0]["asset_id"], "duration": 0.5}]})
        self.assertEqual(len(final['video']['metadata']['scene_chapters']), 2, final['video']['metadata'])
        expected_start = final['video']['metadata']['scene_chapters'][1]['start_seconds']
        self.assertNotAlmostEqual(expected_start, 0.1, places=3)
        self.submit("video_production", {"video_asset_id": final["video"]["id"],
            "source_asset_ids": [final["source"]["id"]], "rebuild_instructions": "Run registered timeline"})
        from demovideo_maker.chapters import video_chapters
        self.assertEqual(len(video_chapters(self.core, self.core.project(self.pid))), 2, final['video']['metadata'])
        self.page.locator("video.preview").wait_for()
        from playwright.sync_api import expect
        expect(self.page.get_by_role('navigation', name='成片分镜导航').get_by_role('button')).to_have_count(2)
        self.page.locator('.chapter-button').nth(1).click()
        self.page.wait_for_function("start => Math.abs(document.querySelector('video.preview').currentTime - start) < 0.005", arg=expected_start)
        expect(self.page.locator('.chapter-button').nth(1)).to_have_attribute('aria-current', 'true')
        self.page.locator('.chapter-button').nth(0).click()
        self.page.wait_for_function("document.querySelector('video.preview').currentTime < 0.05")
        self.page.locator('video.preview').evaluate('(video) => {video.currentTime=0.25;}')
        expect(self.page.locator('.chapter-button').nth(1)).to_have_attribute('aria-current', 'true')
        for width in (1440, 390):
            self.page.set_viewport_size({'width': width, 'height': 1000})
            layout = self.page.locator('.video-chapters').evaluate('''nav => {
                const originals = [...nav.children];
                const saved = originals.map(b => b.textContent);
                while (nav.children.length < 10) nav.append(originals[0].cloneNode(true));
                [...nav.children].forEach(b => b.textContent = '很长的分镜名称'.repeat(12));
                const buttons = [...nav.children];
                const widths = buttons.map(b => b.getBoundingClientRect().width);
                const result = {width: nav.getBoundingClientRect().width,
                    videoWidth: document.querySelector('video.preview').getBoundingClientRect().width,
                    overflow: nav.scrollWidth - nav.clientWidth, spread: Math.max(...widths)-Math.min(...widths),
                    truncated: buttons.every(b => b.scrollWidth > b.clientWidth && getComputedStyle(b).textOverflow === 'ellipsis')};
                nav.replaceChildren(...originals);
                originals.forEach((b,i) => b.textContent = saved[i]);
                return result;
            }''')
            self.assertAlmostEqual(layout['width'], layout['videoWidth'], delta=1)
            self.assertLessEqual(layout['overflow'], 1)
            self.assertLessEqual(layout['spread'], 1)
            self.assertTrue(layout['truncated'])
        self.page.set_viewport_size({'width': 1440, 'height': 1000})
        self.page.locator(".stage-button.done").nth(3).wait_for()
        self.assertFalse(self.page.locator("#confirm").is_visible())
        self.assertFalse(self.page.locator(".actionbar").is_visible())
        self.assertEqual(self.core.next_action(self.pid)["next_action"], "completed")
        self.page.locator("#change-scope").select_option("scene:s1")
        self.page.locator("#change-feedback").fill("仅延长这个片段的结果停留")
        self.page.wait_for_timeout(1400)
        self.assertEqual(self.page.locator("#change-scope").input_value(), "scene:s1")
        self.assertEqual(self.page.locator("#change-feedback").input_value(), "仅延长这个片段的结果停留")
        self.screenshot("video-dark.png")
        self.page.locator("#request-change").click()
        self.page.locator("h2").filter(has_text="分镜与素材").wait_for()
        self.assertIn("current", self.page.locator(".stage-button").nth(3).get_attribute("class"))
        self.assertEqual(self.core.next_action(self.pid)["stage"], "shot_script")
        task = self.core.claim(self.pid, "shot_script")
        self.assertIn('"scene_id":"s1"', task["requested_change"])


if __name__ == "__main__":
    unittest.main()
