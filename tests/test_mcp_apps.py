import base64
import copy
import zipfile
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from unittest.mock import patch

from demovideo_maker.core import Core, dumps
from demovideo_maker.mcp_server import DEFAULT_CHUNK_SIZE, MCPServer, UI_MIME_TYPE, UI_RESOURCE_URI, VIEW_TTL_SECONDS, serve_stdio
from demovideo_maker.workbench import MEDIA_STREAM_PROTOCOL, WorkbenchServer, ensure_local_preview, existing, metadata_path
from test_workflow import ANALYSIS, SHOTS, STORY


def _advance_to_delivered_video(core, root, name="Demo App"):
    pid = core.create(name, "Make a 30s demo", str(root))["project_id"]

    for stage_id, content in (("product_analysis", ANALYSIS), ("story_design", STORY), ("shot_script", SHOTS)):
        ex = core.claim(pid, stage_id)["execution_id"]
        rev = core.submit(ex, content)["revision"]
        core.confirm(pid, stage_id, rev, continue_in_host=False)

    clip = Path(root) / "clip1.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"A" * 1024)
    clip_asset = core.register_asset(pid, str(clip), "video", "Scene 1 clip")
    ex = core.claim(pid, "material_preparation")["execution_id"]
    rev = core.submit(ex, {
        "materials": [{"scene_id": SHOTS["scenes"][0]["id"], "asset_id": clip_asset["id"]}],
        "report": "Ready",
    })["revision"]
    core.confirm(pid, "material_preparation", rev, continue_in_host=False)

    final_video = Path(root) / "final.mp4"
    final_video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"V" * 4096)
    video_asset = core.register_asset(pid, str(final_video), "video", "Final video", metadata={
        "verified_media": True,
        "duration_seconds": 3.0,
    })
    source_asset = core.register_asset(pid, str(final_video), "source", "Source")
    ex = core.claim(pid, "video_production")["execution_id"]
    vid_rev = core.submit(ex, {
        "video_asset_id": video_asset["id"],
        "source_asset_ids": [source_asset["id"]],
        "rebuild_instructions": "Fixture",
    })["revision"]
    return pid, clip_asset["id"], video_asset["id"], vid_rev


class MCPAppsProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.core = Core(self.root / "data")
        self.server = MCPServer(self.core, local_origin_fn=lambda _core: "http://127.0.0.1:43210")

    def tearDown(self):
        self.tmp.cleanup()

    def test_initialize_tools_and_ui_resource(self):
        init = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-21"},
        })
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-21")
        self.assertEqual(init["result"]["serverInfo"]["name"], "demovideo-maker")

        # Notifications return None
        self.assertIsNone(self.server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        tools_res = self.server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in tools_res["result"]["tools"]}
        self.assertIn("dvm_open_workbench", tools)
        self.assertEqual(tools["dvm_open_workbench"]["_meta"]["ui"]["resourceUri"], UI_RESOURCE_URI)
        self.assertEqual(tools["dvm_open_workbench"]["_meta"]["ui/resourceUri"], UI_RESOURCE_URI)
        self.assertEqual(tools["dvm_open_workbench"]["inputSchema"]["properties"]["display_mode"]["default"], "fullscreen")
        self.assertIn("dvm_workbench_status", tools)
        self.assertNotIn("_meta", tools["dvm_workbench_status"])
        self.assertIn("view_id", tools["dvm_get_project"]["inputSchema"]["properties"])
        self.assertIn("display_mode", tools["dvm_get_project"]["inputSchema"]["properties"])
        self.assertIn("dvm_read_asset_chunk", tools)
        self.assertEqual(DEFAULT_CHUNK_SIZE, 131072)
        self.assertEqual(tools["dvm_read_asset_chunk"]["inputSchema"]["properties"]["length"]["default"], 131072)
        self.assertIn("dvm_ensure_local_preview", tools)
        self.assertIn("dvm_choose_review_mode", tools)
        self.assertEqual(tools["dvm_choose_review_mode"]["_meta"]["ui"]["resourceUri"], UI_RESOURCE_URI)
        self.assertEqual(tools["dvm_choose_review_mode"]["_meta"]["ui/resourceUri"], UI_RESOURCE_URI)
        self.assertIn("dvm_confirm_project_mode_change", tools)
        self.assertEqual(
            tools["dvm_confirm_project_mode_change"]["_meta"]["ui"],
            {"resourceUri": UI_RESOURCE_URI, "visibility": ["app"]},
        )
        self.assertIn("dvm_set_preferences", tools)
        self.assertNotIn("_meta", tools["dvm_set_preferences"])
        self.assertIn("dvm_open_login_gate", tools)
        self.assertEqual(tools["dvm_open_login_gate"]["_meta"]["ui"]["resourceUri"], UI_RESOURCE_URI)
        self.assertEqual(tools["dvm_open_login_gate"]["_meta"]["ui/resourceUri"], UI_RESOURCE_URI)

        res_list = self.server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertEqual(res_list["result"]["resources"][0]["uri"], UI_RESOURCE_URI)
        self.assertEqual(res_list["result"]["resources"][0]["mimeType"], UI_MIME_TYPE)

        res_read = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })
        item = res_read["result"]["contents"][0]
        self.assertEqual(item["mimeType"], UI_MIME_TYPE)
        self.assertEqual(item["_meta"]["ui"], {"prefersBorder": True})
        self.assertEqual(item["_meta"]["openai/widgetMinFrameHeight"], 45)
        self.assertNotIn("csp", item["_meta"]["ui"])
        html = item["text"]
        self.assertIn("<!doctype html>", html)
        self.assertIn("ui/initialize", html)
        self.assertIn("dvm_read_asset_chunk", html)
        self.assertIn("dvm_ensure_local_preview", html)
        self.assertIn("点击打开本地预览", html)
        self.assertIn("availableDisplayModes", html)
        self.assertNotIn("autoExpandAttempted", html)
        self.assertNotIn("maybeAutoRequestFullscreen", html)
        self.assertIn("focus_seq", html)
        self.assertIn("ui/request-display-mode", html)
        self.assertNotIn("确认分镜后制作素材", html)
        self.assertIn("else if(makingMaterials)", html)
        self.assertIn("MCP_CHUNK_LENGTH=524288", html)
        self.assertIn("MAX_INLINE_VIDEO_BYTES=32*1024*1024", html)
        self.assertIn("MAX_DATA_URL_BYTES=8*1024*1024", html)
        self.assertIn("mountVideoWithFallback", html)
        self.assertIn("宿主沙箱限制本地流式地址，正在通过 MCP 通道加载视频…", html)
        self.assertIn("视频已通过 MCP 通道加载", html)
        self.assertIn("ensureEntryDataUrl", html)
        self.assertIn("loadViaLocalPreview", html)
        self.assertIn('stage:"shot_script"', html)
        self.assertIn("shouldSeekSceneStart", html)
        self.assertIn("source_asset_id", html)
        self.assertIn("function makeId()", html)
        self.assertNotIn("crypto.randomUUID()", html)
        self.assertIn("function isGroupInProgress(g)", html)
        self.assertIn('(isGroupInProgress(g)?" loading":"")', html)
        self.assertIn('(sceneLoading?" loading":"")', html)
        self.assertIn(".stage-button.loading .stage-number::after", html)
        self.assertIn("@property --dvm-ring-angle", html)
        self.assertIn("@keyframes dvm-ring-spin", html)
        self.assertIn(".scene-button.loading{", html)
        self.assertIn("prefers-reduced-motion:reduce", html)
        self.assertIn(".video-layout{grid-template-columns:minmax(0,1fr);align-items:start}", html)
        self.assertIn("function applyDisplayMode()", html)
        self.assertIn("document.documentElement.dataset.displayMode=displayMode", html)
        self.assertIn(':root[data-display-mode="inline"] .stages', html)
        self.assertIn("ui/notifications/size-changed", html)
        self.assertIn("ResizeObserver", html)
        self.assertIn("function scheduleSizeReport()", html)
        self.assertIn('html[data-display-mode="inline"],html[data-display-mode="inline"] body{height:auto;min-height:0}', html)
        self.assertIn(':root[data-display-mode="inline"] .shot-layout>.section{max-height:none;overflow-y:visible}', html)
        self.assertIn("max-height:460px", html)
        self.assertEqual(VIEW_TTL_SECONDS, 300.0)

    def test_stage_save_confirm_and_scoped_change_via_mcp(self):
        pid = self.core.create("MCP Demo", "Show MCP Apps", str(self.root))["project_id"]
        ex = self.core.claim(pid, "product_analysis")["execution_id"]
        rev = self.core.submit(ex, ANALYSIS)["revision"]

        opened = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid, "stage": "product_analysis"}},
        })["result"]
        self.assertFalse(opened["isError"])
        self.assertEqual(opened["structuredContent"]["project"]["id"], pid)
        self.assertEqual(opened["structuredContent"]["stage"], "product_analysis")

        # Save draft edit
        edited = copy.deepcopy(ANALYSIS)
        edited["summary"] = "Updated summary in MCP Apps"
        saved = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "dvm_save_stage",
                "arguments": {"project_id": pid, "stage": "product_analysis", "base_revision": rev, "content": edited},
            },
        })["result"]
        self.assertFalse(saved["isError"])
        draft_rev = saved["structuredContent"]["revision"]
        self.assertNotEqual(draft_rev, rev)

        # Confirm via MCP (continue_in_host=False, returns continuation_message for ui/message)
        confirmed = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_stage",
                "arguments": {
                    "project_id": pid,
                    "stage": "product_analysis",
                    "revision": draft_rev,
                    "content": edited,
                    "request_id": "req-mcp-1",
                },
            },
        })["result"]
        self.assertFalse(confirmed["isError"])
        self.assertEqual(confirmed["structuredContent"]["next"]["next_action"], "execute")
        self.assertEqual(confirmed["structuredContent"]["next"]["stage"], "story_design")
        self.assertEqual(
            confirmed["structuredContent"]["continuation_message"],
            f"已确认「产品分析」，请继续进入「故事大纲」（项目 {pid}）",
        )

        # Scoped change on delivered video works without host binding
        pid2, _, _, vid_rev = _advance_to_delivered_video(self.core, self.root)
        changed = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "dvm_request_change",
                "arguments": {
                    "project_id": pid2,
                    "revision": vid_rev,
                    "feedback": "Trim intro by 1s",
                    "scope": "scene",
                    "scene_id": SHOTS["scenes"][0]["id"],
                    "request_id": "chg-mcp-1",
                },
            },
        })["result"]
        self.assertFalse(changed["isError"])
        self.assertEqual(changed["structuredContent"]["next"]["stage"], "shot_script")
        self.assertEqual(
            changed["structuredContent"]["continuation_message"],
            f"已提交「分镜脚本」的修改意见，请按最新反馈调整（项目 {pid2}）",
        )

    def test_chunked_asset_read_and_security(self):
        pid, clip_id, _, _ = _advance_to_delivered_video(self.core, self.root)
        other = self.core.create("Other", "Other brief", str(self.root))["project_id"]

        # Read in small chunks and reassemble
        reassembled = bytearray()
        offset = 0
        chunks = 0
        while True:
            res = self.server.handle_request({
                "jsonrpc": "2.0",
                "id": 20 + chunks,
                "method": "tools/call",
                "params": {
                    "name": "dvm_read_asset_chunk",
                    "arguments": {"project_id": pid, "asset_id": clip_id, "offset": offset, "length": 300},
                },
            })["result"]
            self.assertFalse(res["isError"])
            data = res["structuredContent"]
            self.assertEqual(data["mime_type"], "video/mp4")
            self.assertTrue(data["safe_media"])
            reassembled.extend(base64.b64decode(data["data_base64"]))
            offset = data["next_offset"]
            chunks += 1
            if data["done"]:
                break
        self.assertGreater(chunks, 1)
        self.assertEqual(bytes(reassembled), (self.root / "clip1.mp4").read_bytes())

        # Cross-project asset access is rejected
        bad = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "dvm_read_asset_chunk",
                "arguments": {"project_id": other, "asset_id": clip_id},
            },
        })["result"]
        self.assertTrue(bad["isError"])

        # Default chunk size is 128 KiB (131072 bytes) for assets larger than 128 KiB
        big_clip = self.root / "big_clip.mp4"
        big_bytes = b"\x00\x00\x00\x18ftypmp42" + (b"B" * (200 * 1024))
        big_clip.write_bytes(big_bytes)
        big_asset = self.core.register_asset(pid, str(big_clip), "video", "200KB clip")
        first = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {
                "name": "dvm_read_asset_chunk",
                "arguments": {"project_id": pid, "asset_id": big_asset["id"], "offset": 0},
            },
        })["result"]["structuredContent"]
        self.assertEqual(first["length"], 131072)
        self.assertFalse(first["done"])
        second = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {
                "name": "dvm_read_asset_chunk",
                "arguments": {"project_id": pid, "asset_id": big_asset["id"], "offset": first["next_offset"]},
            },
        })["result"]["structuredContent"]
        self.assertTrue(second["done"])
        self.assertEqual(
            base64.b64decode(first["data_base64"]) + base64.b64decode(second["data_base64"]),
            big_bytes,
        )

    def test_workbench_status_side_panel_reuse_ttl_and_focus(self):
        now = [100.0]
        server = MCPServer(self.core, clock=lambda: now[0])
        self.assertEqual(server._view_ttl, 300.0)
        pid = self.core.create("Side Panel Demo", "Check reuse", str(self.root))["project_id"]

        # 1. No active views yet
        st0 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "dvm_workbench_status", "arguments": {"project_id": pid, "stage": "product_analysis"}},
        })["result"]["structuredContent"]
        self.assertFalse(st0["already_open"])
        self.assertFalse(st0["already_open_in_side_panel"])
        self.assertFalse(st0["in_side_panel"])
        self.assertEqual(st0["active_side_panel_views"], 0)
        self.assertEqual(st0["active_views"], 0)
        self.assertEqual(st0["focus_seq"], 0)

        # 2. Inline view does NOT register as an active side-panel view
        server.handle_request({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "dvm_get_project",
                "arguments": {"project_id": pid, "view_id": "view-1", "display_mode": "inline"},
            },
        })
        st1 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "dvm_workbench_status", "arguments": {"project_id": pid, "stage": "story_design"}},
        })["result"]["structuredContent"]
        self.assertFalse(st1["already_open"])
        self.assertFalse(st1["already_open_in_side_panel"])
        self.assertFalse(st1["in_side_panel"])
        self.assertEqual(st1["active_side_panel_views"], 0)
        self.assertEqual(st1["active_views"], 0)
        self.assertEqual(st1["focus_seq"], 0)

        # 3. View switches to fullscreen (side panel) -> reused & in_side_panel is True
        server.handle_request({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "dvm_get_project",
                "arguments": {"project_id": pid, "view_id": "view-1", "display_mode": "fullscreen"},
            },
        })
        st2 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "dvm_workbench_status", "arguments": {"project_id": pid, "stage": "shot_script"}},
        })["result"]["structuredContent"]
        self.assertTrue(st2["already_open"])
        self.assertTrue(st2["already_open_in_side_panel"])
        self.assertTrue(st2["in_side_panel"])
        self.assertEqual(st2["active_side_panel_views"], 1)
        self.assertEqual(st2["focus_stage"], "shot_script")
        self.assertEqual(st2["focus_seq"], 1)

        # 4. Side-panel view stays alive across background tab throttling (60s < 300s TTL)
        now[0] += 60.0
        st2b = server.handle_request({
            "jsonrpc": "2.0",
            "id": 31,
            "method": "tools/call",
            "params": {"name": "dvm_workbench_status", "arguments": {"project_id": pid, "stage": "shot_script"}},
        })["result"]["structuredContent"]
        self.assertTrue(st2b["already_open_in_side_panel"])
        self.assertEqual(st2b["active_side_panel_views"], 1)
        self.assertEqual(st2b["focus_seq"], 2)

        # 5. Subsequent dvm_get_project receives focus_stage & focus_seq
        got = server.handle_request({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "dvm_get_project",
                "arguments": {"project_id": pid, "view_id": "view-1", "display_mode": "fullscreen"},
            },
        })["result"]["structuredContent"]
        self.assertEqual(got["focus_stage"], "shot_script")
        self.assertEqual(got["focus_seq"], 2)

        # 6. Switching from fullscreen back to inline immediately unregisters the side-panel view
        server.handle_request({
            "jsonrpc": "2.0",
            "id": 61,
            "method": "tools/call",
            "params": {
                "name": "dvm_get_project",
                "arguments": {"project_id": pid, "view_id": "view-1", "display_mode": "inline"},
            },
        })
        st3 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "dvm_workbench_status", "arguments": {"project_id": pid, "stage": "video_production"}},
        })["result"]["structuredContent"]
        self.assertFalse(st3["already_open"])
        self.assertFalse(st3["already_open_in_side_panel"])
        self.assertFalse(st3["in_side_panel"])
        self.assertEqual(st3["active_side_panel_views"], 0)
        self.assertEqual(st3["active_views"], 0)
        self.assertEqual(st3["focus_seq"], 2)

        # 7. Re-register fullscreen, then advance clock past 300s TTL -> expires
        server.handle_request({
            "jsonrpc": "2.0",
            "id": 71,
            "method": "tools/call",
            "params": {
                "name": "dvm_get_project",
                "arguments": {"project_id": pid, "view_id": "view-2", "display_mode": "fullscreen"},
            },
        })
        now[0] += 305.0
        st4 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "dvm_workbench_status", "arguments": {"project_id": pid, "stage": "video_production"}},
        })["result"]["structuredContent"]
        self.assertFalse(st4["already_open"])
        self.assertFalse(st4["already_open_in_side_panel"])
        self.assertFalse(st4["in_side_panel"])
        self.assertEqual(st4["active_side_panel_views"], 0)
        self.assertEqual(st4["active_views"], 0)
        self.assertEqual(st4["focus_seq"], 2)

    def test_open_workbench_default_fullscreen_and_override(self):
        pid = self.core.create("Display Mode Demo", "Check default fullscreen", str(self.root))["project_id"]

        opened_default = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 30,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid}},
        })["result"]
        self.assertFalse(opened_default["isError"])
        self.assertEqual(opened_default["structuredContent"]["display_mode"], "fullscreen")

        opened_inline = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 31,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid, "display_mode": "inline"}},
        })["result"]
        self.assertFalse(opened_inline["isError"])
        self.assertEqual(opened_inline["structuredContent"]["display_mode"], "inline")

        opened_bad = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 32,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid, "display_mode": "popup"}},
        })["result"]
        self.assertTrue(opened_bad["isError"])

    def test_auto_fullscreen_claimed_once_and_persisted_across_restarts(self):
        pid = self.core.create("Auto Fullscreen Demo", "Claim once per project", str(self.root))["project_id"]

        # 1. First open on a fresh project offers auto_fullscreen=True (for fullscreen mode), False for inline
        opened_inline = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 33,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid, "display_mode": "inline"}},
        })["result"]["structuredContent"]
        self.assertFalse(opened_inline["auto_fullscreen"])

        opened1 = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 34,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid}},
        })["result"]["structuredContent"]
        self.assertTrue(opened1["auto_fullscreen"])

        # 2. Normal dvm_get_project does not claim
        plain = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 35,
            "method": "tools/call",
            "params": {"name": "dvm_get_project", "arguments": {"project_id": pid}},
        })["result"]["structuredContent"]
        self.assertFalse(plain["auto_fullscreen_granted"])

        # 3. First claim succeeds and writes persistent marker
        claim1 = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 36,
            "method": "tools/call",
            "params": {"name": "dvm_get_project", "arguments": {"project_id": pid, "claim_auto_fullscreen": True}},
        })["result"]["structuredContent"]
        self.assertTrue(claim1["auto_fullscreen_granted"])
        marker = self.core.root / "projects" / pid / "mcp_auto_fullscreen.json"
        self.assertTrue(marker.exists())

        # 4. Second claim (even from a brand-new MCPServer instance simulating restart/remount) is denied
        fresh_server = MCPServer(self.core)
        claim2 = fresh_server.handle_request({
            "jsonrpc": "2.0",
            "id": 37,
            "method": "tools/call",
            "params": {"name": "dvm_get_project", "arguments": {"project_id": pid, "claim_auto_fullscreen": True}},
        })["result"]["structuredContent"]
        self.assertFalse(claim2["auto_fullscreen_granted"])

        opened2 = fresh_server.handle_request({
            "jsonrpc": "2.0",
            "id": 38,
            "method": "tools/call",
            "params": {"name": "dvm_open_workbench", "arguments": {"project_id": pid}},
        })["result"]["structuredContent"]
        self.assertFalse(opened2["auto_fullscreen"])

        # 5. Rendered UI HTML includes one-time auto-fullscreen claim wiring
        html = fresh_server.handle_request({
            "jsonrpc": "2.0",
            "id": 39,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })["result"]["contents"][0]["text"]
        self.assertIn("maybeAutoOpenFullscreen", html)
        self.assertIn("claim_auto_fullscreen", html)
        self.assertIn("auto_fullscreen_granted", html)

    def test_choose_review_mode_and_login_gate_inline_cards(self):
        # 1. dvm_choose_review_mode returns choose_mode payload with auto_fullscreen=False
        choose_res = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 70,
            "method": "tools/call",
            "params": {
                "name": "dvm_choose_review_mode",
                "arguments": {
                    "project_name": "MyProduct",
                    "source": "https://app.example.test",
                    "brief": "60s product demo",
                },
            },
        })["result"]
        self.assertFalse(choose_res["isError"])
        choose_sc = choose_res["structuredContent"]
        self.assertEqual(choose_sc["view_kind"], "choose_mode")
        self.assertFalse(choose_sc["auto_fullscreen"])
        self.assertEqual(choose_sc["context"]["project_name"], "MyProduct")
        self.assertIsNone(choose_sc["preferences"]["default_mode"])

        # 2. dvm_set_preferences persists default_mode and returns elegant continuation_message
        set_interactive = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 71,
            "method": "tools/call",
            "params": {
                "name": "dvm_set_preferences",
                "arguments": {"default_mode": "interactive"},
            },
        })["result"]
        self.assertFalse(set_interactive["isError"])
        self.assertEqual(set_interactive["structuredContent"]["preferences"]["default_mode"], "interactive")
        self.assertEqual(
            set_interactive["structuredContent"]["continuation_message"],
            "已选择「逐步骤审阅」作为默认制作方式，请继续。",
        )

        set_auto = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 72,
            "method": "tools/call",
            "params": {
                "name": "dvm_set_preferences",
                "arguments": {"default_mode": "automatic"},
            },
        })["result"]
        self.assertFalse(set_auto["isError"])
        self.assertEqual(set_auto["structuredContent"]["preferences"]["default_mode"], "automatic")
        self.assertEqual(
            set_auto["structuredContent"]["continuation_message"],
            "已选择「一键成片」作为默认制作方式，请继续。",
        )

        # 3. dvm_open_login_gate returns login_gate payload with project, url, browser, auto_fullscreen=False
        pid = self.core.create("WebApp", "Demo", "https://portal.example.test")["project_id"]
        login_res = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 73,
            "method": "tools/call",
            "params": {
                "name": "dvm_open_login_gate",
                "arguments": {
                    "project_id": pid,
                    "browser": "msedge",
                    "reason": "检测到企业 SSO 登录页",
                },
            },
        })["result"]
        self.assertFalse(login_res["isError"])
        login_sc = login_res["structuredContent"]
        self.assertEqual(login_sc["view_kind"], "login_gate")
        self.assertFalse(login_sc["auto_fullscreen"])
        self.assertEqual(login_sc["project"]["id"], pid)
        self.assertEqual(login_sc["url"], "https://portal.example.test")
        self.assertEqual(login_sc["browser"], "msedge")
        self.assertEqual(login_sc["reason"], "检测到企业 SSO 登录页")

    def test_project_scoped_mode_switch_card_and_app_only_confirmation(self):
        from demovideo_maker.preferences import get_preferences, update_preferences

        # Global preference starts as interactive
        update_preferences(self.core, default_mode="interactive")
        pid = self.core.create("ScopedApp", "Initial brief")["project_id"]
        self.assertEqual(self.core.project(pid)["mode"], "interactive")

        # Direct dvm_update_settings mode change is rejected, while same-mode brief update succeeds
        blocked = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 74,
            "method": "tools/call",
            "params": {
                "name": "dvm_update_settings",
                "arguments": {
                    "project_id": pid,
                    "base_version": 1,
                    "brief": "Initial brief",
                    "mode": "automatic",
                },
            },
        })["result"]
        self.assertTrue(blocked["isError"])
        self.assertIn("MODE_CHANGE_REQUIRES_CONFIRMATION", blocked["content"][0]["text"])

        same_mode = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 75,
            "method": "tools/call",
            "params": {
                "name": "dvm_update_settings",
                "arguments": {
                    "project_id": pid,
                    "base_version": 1,
                    "brief": "Refined brief",
                    "mode": "interactive",
                },
            },
        })["result"]
        self.assertFalse(same_mode["isError"])
        self.assertEqual(self.core.project(pid)["version"], 2)

        # Put product_analysis into awaiting_review so we verify mode switch never auto-confirms it
        task = self.core.claim(pid, "product_analysis")
        self.core.submit(task["execution_id"], ANALYSIS)
        self.assertEqual(self.core.next_action(pid)["next_action"], "review")

        # Open project-scoped mode switch card
        card_res = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 76,
            "method": "tools/call",
            "params": {
                "name": "dvm_choose_review_mode",
                "arguments": {
                    "project_id": pid,
                    "target_mode": "automatic",
                    "reason": "用户本次希望直接一键成片",
                },
            },
        })["result"]
        self.assertFalse(card_res["isError"])
        card_sc = card_res["structuredContent"]
        self.assertEqual(card_sc["view_kind"], "choose_mode")
        self.assertEqual(card_sc["scope"], "project")
        self.assertFalse(card_sc["auto_fullscreen"])
        self.assertEqual(card_sc["project_id"], pid)
        self.assertEqual(card_sc["current_mode"], "interactive")
        self.assertEqual(card_sc["target_mode"], "automatic")
        self.assertEqual(card_sc["base_version"], 2)
        self.assertTrue(card_sc["request_id"].startswith("mcr_"))

        # Wrong mode or stale version is rejected
        wrong_mode = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 77,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_project_mode_change",
                "arguments": {
                    "project_id": pid,
                    "request_id": card_sc["request_id"],
                    "target_mode": "interactive",
                    "base_version": 2,
                },
            },
        })["result"]
        self.assertTrue(wrong_mode["isError"])

        # Confirm via app-only tool: updates only this project, leaves global preference untouched & keeps awaiting_review
        confirm_res = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 78,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_project_mode_change",
                "arguments": {
                    "project_id": pid,
                    "request_id": card_sc["request_id"],
                    "target_mode": "automatic",
                    "base_version": 2,
                },
            },
        })["result"]
        self.assertFalse(confirm_res["isError"])
        confirm_sc = confirm_res["structuredContent"]
        self.assertEqual(confirm_sc["mode"], "automatic")
        self.assertEqual(confirm_sc["version"], 3)
        self.assertIn("全局偏好不变", confirm_sc["continuation_message"])
        self.assertIn("待审", confirm_sc["continuation_message"])
        self.assertEqual(self.core.project(pid)["mode"], "automatic")
        self.assertEqual(get_preferences(self.core)["default_mode"], "interactive")
        self.assertEqual(self.core.next_action(pid)["next_action"], "review")

        # Replay of consumed request fails
        replay = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 79,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_project_mode_change",
                "arguments": {
                    "project_id": pid,
                    "request_id": card_sc["request_id"],
                    "target_mode": "automatic",
                    "base_version": 2,
                },
            },
        })["result"]
        self.assertTrue(replay["isError"])
        self.assertIn("REQUEST_ALREADY_USED", replay["content"][0]["text"])

        # Rendered HTML contains project-scoped mode switch card and app-only confirmation call
        html = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 791,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })["result"]["contents"][0]["text"]
        self.assertIn("dvm_confirm_project_mode_change", html)
        self.assertIn("confirmProjectModeSwitch", html)
        self.assertIn("keepProjectMode", html)
        self.assertIn("project-mode-card", html)
        self.assertIn("pending_mode_change", html)

        # Automatic -> interactive scenario: pending card blocks execution, keep consumes request on server
        update_preferences(self.core, default_mode="automatic")
        auto_pid = self.core.create("AutoScoped", "Demo", mode="automatic")["project_id"]
        self.assertEqual(self.core.project(auto_pid)["mode"], "automatic")
        auto_card = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 80,
            "method": "tools/call",
            "params": {
                "name": "dvm_choose_review_mode",
                "arguments": {
                    "project_id": auto_pid,
                    "target_mode": "interactive",
                    "reason": "用户希望本次逐步审阅",
                },
            },
        })["result"]["structuredContent"]
        self.assertEqual(self.core.next_action(auto_pid)["next_action"], "confirm_mode_change")

        # Keep consumes pending request without changing project mode or global preferences
        keep_res = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 81,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_project_mode_change",
                "arguments": {
                    "project_id": auto_pid,
                    "request_id": auto_card["request_id"],
                    "target_mode": "interactive",
                    "base_version": auto_card["base_version"],
                    "decision": "keep",
                },
            },
        })["result"]
        self.assertFalse(keep_res["isError"])
        self.assertEqual(keep_res["structuredContent"]["decision"], "keep")
        self.assertEqual(keep_res["structuredContent"]["mode"], "automatic")
        self.assertEqual(self.core.project(auto_pid)["mode"], "automatic")
        self.assertEqual(get_preferences(self.core)["default_mode"], "automatic")
        self.assertIsNone(self.core.project(auto_pid)["pending_mode_change"])
        self.assertEqual(self.core.next_action(auto_pid)["next_action"], "execute")

        # Replaying the kept card to switch fails
        replay_after_keep = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 82,
            "method": "tools/call",
            "params": {
                "name": "dvm_confirm_project_mode_change",
                "arguments": {
                    "project_id": auto_pid,
                    "request_id": auto_card["request_id"],
                    "target_mode": "interactive",
                    "base_version": auto_card["base_version"],
                    "decision": "switch",
                },
            },
        })["result"]
        self.assertTrue(replay_after_keep["isError"])
        self.assertIn("REQUEST_ALREADY_USED", replay_after_keep["content"][0]["text"])

        # 4. Rendered MCP UI HTML/JS/CSS contains both inline cards and display-mode hiding rules
        html = self.server.handle_request({
            "jsonrpc": "2.0",
            "id": 74,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })["result"]["contents"][0]["text"]
        self.assertIn("buildChooseModeCard", html)
        self.assertIn("buildLoginGateCard", html)
        self.assertIn("dvm_set_preferences", html)
        self.assertIn("逐步骤审阅（推荐）", html)
        self.assertIn("一键成片", html)
        self.assertIn("已完成登录，继续", html)
        self.assertIn("不需要登录，直接继续", html)
        self.assertIn("已在独立窗口完成登录，请检查页面并继续", html)
        self.assertIn("当前产品无需登录，请直接按未登录页面继续分析制作", html)
        self.assertIn(':root[data-view-kind="choose_mode"] #display-mode', html)
        self.assertIn(':root[data-view-kind="login_gate"] #display-mode', html)

    def test_ensure_local_preview_for_stage3_clip_and_stage4_video(self):
        calls = []

        def fake_preview(core, project_id, *, asset_id=None, stage="video_production", theme="auto", start_server=True):
            calls.append({"project_id": project_id, "asset_id": asset_id, "stage": stage, "theme": theme, "start_server": start_server})
            return {
                "available": True,
                "workbench_url": f"http://127.0.0.1:9999/projects/{project_id}?stage={stage}&theme={theme}#token=t",
                "video_stream_url": f"http://127.0.0.1:9999/media-stream/tok-{asset_id}",
            }

        server = MCPServer(self.core, local_preview_fn=fake_preview)
        pid, clip_id, video_id, _ = _advance_to_delivered_video(self.core, self.root)

        # Stage 3 scene clip preview
        res3 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 40,
            "method": "tools/call",
            "params": {
                "name": "dvm_ensure_local_preview",
                "arguments": {"project_id": pid, "asset_id": clip_id, "stage": "shot_script", "theme": "dark"},
            },
        })["result"]
        self.assertFalse(res3["isError"])
        self.assertIn("stage=shot_script", res3["structuredContent"]["workbench_url"])
        self.assertEqual(res3["structuredContent"]["video_stream_url"], f"http://127.0.0.1:9999/media-stream/tok-{clip_id}")
        self.assertEqual(calls[-1]["asset_id"], clip_id)
        self.assertEqual(calls[-1]["stage"], "shot_script")

        # Stage 4 final video preview (defaults to video_production asset)
        res4 = server.handle_request({
            "jsonrpc": "2.0",
            "id": 41,
            "method": "tools/call",
            "params": {
                "name": "dvm_ensure_local_preview",
                "arguments": {"project_id": pid},
            },
        })["result"]
        self.assertFalse(res4["isError"])
        self.assertIn("stage=video_production", res4["structuredContent"]["workbench_url"])
        self.assertEqual(res4["structuredContent"]["video_stream_url"], f"http://127.0.0.1:9999/media-stream/tok-{video_id}")
        self.assertEqual(calls[-1]["asset_id"], video_id)
        self.assertEqual(calls[-1]["stage"], "video_production")

    def test_ui_resource_omits_csp_and_does_not_block_on_local_origin(self):
        called = []

        def unexpected_origin(_core):
            called.append(True)
            raise RuntimeError("should not be called during resources/read")

        server = MCPServer(self.core, local_origin_fn=unexpected_origin)
        res_read = server.handle_request({
            "jsonrpc": "2.0",
            "id": 50,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })
        ui_meta = res_read["result"]["contents"][0]["_meta"]["ui"]
        self.assertEqual(ui_meta, {"prefersBorder": True})
        self.assertNotIn("csp", ui_meta)
        self.assertEqual(called, [])

    def test_ui_resource_csp_composable_flags_and_deduplication(self):
        # 1. Resource domains only (does not invoke local_origin_fn)
        called = []

        def unexpected_origin(_core):
            called.append(True)
            return "http://127.0.0.1:43210"

        server_res = MCPServer(
            self.core,
            local_origin_fn=unexpected_origin,
            csp_resource_domains=["blob:, data:", "blob:", " "],
        )
        ui_res = server_res.handle_request({
            "jsonrpc": "2.0",
            "id": 51,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })["result"]["contents"][0]["_meta"]["ui"]
        self.assertEqual(ui_res, {"prefersBorder": True, "csp": {"resourceDomains": ["blob:", "data:"]}})
        self.assertEqual(called, [])

        # 2. Combined csp_local_origin + resourceDomains + connectDomains (deduplicated, exact loopback origin)
        server_combo = MCPServer(
            self.core,
            local_origin_fn=lambda _core: "http://127.0.0.1:43210",
            csp_local_origin=True,
            csp_resource_domains=["blob:,data:", "http://127.0.0.1:43210"],
            csp_connect_domains=["http://127.0.0.1:43210", "https://api.example.test"],
        )
        ui_combo = server_combo.handle_request({
            "jsonrpc": "2.0",
            "id": 52,
            "method": "resources/read",
            "params": {"uri": UI_RESOURCE_URI},
        })["result"]["contents"][0]["_meta"]["ui"]
        self.assertEqual(
            ui_combo,
            {
                "prefersBorder": True,
                "csp": {
                    "resourceDomains": ["http://127.0.0.1:43210", "blob:", "data:"],
                    "connectDomains": ["http://127.0.0.1:43210", "https://api.example.test"],
                },
            },
        )

        # 3. Invalid or wildcard local origins are rejected cleanly without failing resources/read
        for bad_origin in ("http://127.0.0.1:*", "http://localhost:0", "http://localhost:70000", "http://example.com:8080", None):
            server_bad = MCPServer(self.core, local_origin_fn=lambda _core, o=bad_origin: o, csp_local_origin=True)
            ui_bad = server_bad.handle_request({
                "jsonrpc": "2.0",
                "id": 53,
                "method": "resources/read",
                "params": {"uri": UI_RESOURCE_URI},
            })["result"]["contents"][0]["_meta"]["ui"]
            self.assertEqual(ui_bad, {"prefersBorder": True})

    def test_serve_stdio_roundtrip(self):
        req_lines = "\n".join([
            dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-21"}}),
            dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": UI_RESOURCE_URI}}),
        ]) + "\n"
        out = io.StringIO()
        serve_stdio(self.core, stdin=io.StringIO(req_lines), stdout=out, csp_resource_domains=["blob:,data:"])
        responses = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[1]["id"], 2)
        self.assertEqual(
            responses[2]["result"]["contents"][0]["_meta"]["ui"],
            {"prefersBorder": True, "csp": {"resourceDomains": ["blob:", "data:"]}},
        )


class MediaStreamBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.core = Core(self.root / "data")
        self.server = WorkbenchServer(self.core, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_stream_token_supports_range_and_cross_origin_media(self):
        pid, clip_id, video_id, _ = _advance_to_delivered_video(self.core, self.root)

        # Both stage 3 scene clip and stage 4 final video mint cross-origin Range stream URLs
        for asset_id in (clip_id, video_id):
            req = urllib.request.Request(
                f"{self.server.origin}/api/projects/{pid}/assets/{asset_id}/stream-token",
                data=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.server.token,
                    "Origin": self.server.origin,
                },
            )
            with self.opener.open(req, timeout=5) as resp:
                stream_url = json.load(resp)["data"]["stream_url"]

            # Request with Range and Origin: null (like a sandboxed iframe)
            media_req = urllib.request.Request(
                stream_url,
                headers={"Range": "bytes=0-15", "Origin": "null"},
            )
            with self.opener.open(media_req, timeout=5) as resp:
                self.assertEqual(resp.status, 206)
                self.assertEqual(resp.headers.get("Accept-Ranges"), "bytes")
                self.assertEqual(resp.headers.get("Cross-Origin-Resource-Policy"), "cross-origin")
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
                self.assertEqual(len(resp.read()), 16)

        # Invalid stream token is rejected with 401
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(f"{self.server.origin}/media-stream/not-a-valid-token", timeout=5)
        self.assertEqual(ctx.exception.code, 401)

    def test_health_and_metadata_advertise_media_stream_bridge(self):
        meta = self.server.metadata()
        self.assertTrue(meta["media_stream_bridge"])
        self.assertEqual(meta["media_stream_protocol"], MEDIA_STREAM_PROTOCOL)

        with self.opener.open(f"{self.server.origin}/health", timeout=5) as resp:
            health = json.load(resp)["data"]
        self.assertEqual(health["review_protocol"], 4)
        self.assertTrue(health["media_stream_bridge"])
        self.assertEqual(health["media_stream_protocol"], MEDIA_STREAM_PROTOCOL)
        self.assertTrue(health["artifact_export"])

        metadata_path(self.core).write_text(dumps(meta), encoding="utf-8")
        loaded = existing(self.core)
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded["media_stream_bridge"])
        self.assertEqual(loaded["media_stream_protocol"], MEDIA_STREAM_PROTOCOL)
        self.assertTrue(loaded["artifact_export"])

    def test_video_download_and_artifact_export_endpoints(self):
        pid, _, video_id, _ = _advance_to_delivered_video(self.core, self.root)

        # Stream token with ?download=1 returns attachment Content-Disposition
        req = urllib.request.Request(
            f"{self.server.origin}/api/projects/{pid}/assets/{video_id}/stream-token",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.server.token,
                "Origin": self.server.origin,
            },
        )
        with self.opener.open(req, timeout=5) as resp:
            stream_url = json.load(resp)["data"]["stream_url"]

        dl_req = urllib.request.Request(stream_url + "?download=1", headers={"Origin": "null"})
        with self.opener.open(dl_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
            self.assertIn(f"{pid}-demo.mp4", resp.headers.get("Content-Disposition", ""))

        # Export token + /artifact-export/<token> returns a valid zip containing manifest.json and video.mp4
        exp_req = urllib.request.Request(
            f"{self.server.origin}/api/projects/{pid}/export-token",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.server.token,
                "Origin": self.server.origin,
            },
        )
        with self.opener.open(exp_req, timeout=5) as resp:
            export_url = json.load(resp)["data"]["export_url"]
        self.assertIn("/artifact-export/", export_url)

        zip_req = urllib.request.Request(export_url, headers={"Origin": "null"})
        with self.opener.open(zip_req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "application/zip")
            self.assertIn(f"{pid}-artifacts.zip", resp.headers.get("Content-Disposition", ""))
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
            zip_bytes = resp.read()
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("manifest.json", names)
            self.assertIn("video.mp4", names)

        # Invalid export token returns 401
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(f"{self.server.origin}/artifact-export/bad-token", timeout=5)
        self.assertEqual(ctx.exception.code, 401)

    def test_four_stage_ui_layout_and_more_menu_present(self):
        server = MCPServer(self.core)
        html = server.handle_request({"jsonrpc": "2.0", "id": 99, "method": "resources/read", "params": {"uri": UI_RESOURCE_URI}})["result"]["contents"][0]["text"]
        # Stage 1: radioGroup inline with h3 heading + 功能清单 subtitle + no delete button in analysisEditor
        self.assertIn('radioGroup("介绍方式",["presentation_mode"],[["feature","按功能介绍"],["scenario","按场景介绍"]],true)', html)
        self.assertIn('block("功能清单","（勾选要介绍的功能）")', html)
        self.assertIn("h3 .muted{font-weight:400}", html)
        self.assertNotIn('button("删除",()=>{draft.features.splice', html)
        # Stage 2: no duplicate 故事大纲 block, 简介 single-line, 演示大纲 single-line, compact clickable scenario rows
        self.assertNotIn('block("故事大纲")', html)
        self.assertIn('input("简介",["story_title"],"line")', html)
        self.assertIn('block("演示大纲")', html)
        self.assertIn(".scenario-grid{display:grid;grid-template-columns:1fr;gap:6px}", html)
        self.assertIn('scenario-main', html)
        self.assertIn('aria-pressed', html)
        self.assertNotIn("选择此场景", html)
        # Stage 3: shot-title-row + 旁白 -> 字幕 -> 画面与动作 + script execution order
        self.assertIn("shot-title-row", html)
        self.assertIn('input("旁白",["scenes",i,"narration"])', html)
        self.assertIn('input("字幕",["scenes",i,"caption"])', html)
        self.assertLess(html.index('input("字幕"'), html.index('input("画面与动作"'))
        self.assertLess(html.index('input("起始画面"'), html.index('input("操作顺序"'))
        self.assertLess(html.index('input("操作顺序"'), html.index('input("确切输入 / 指令"'))
        self.assertLess(html.index('input("确切输入 / 指令"'), html.index('input("等待与结果停留"'))
        self.assertLess(html.index('input("等待与结果停留"'), html.index('input("结束画面"'))
        # Stage 4: direct 导出视频 button (no 导出 Artifact 包 or video-more-menu) + inline 修改范围
        self.assertNotIn("video-more-menu", html)
        self.assertNotIn("导出 Artifact 包", html)
        self.assertIn("renderExportVideoButton", html)
        self.assertIn("导出视频", html)
        self.assertIn('callTool("dvm_export_video",args)', html)
        self.assertIn("已导出并在文件管理器中定位：", html)
        self.assertIn('const scopeRow=node("div","inline-field")', html)
        # Inline collapse/expand & auto-collapse after send + accepted-stage default collapse
        self.assertIn('id="toggle-collapse"', html)
        self.assertIn('id="collapsed-summary"', html)
        self.assertIn("document.documentElement.dataset.collapsed", html)
        self.assertIn("autoCollapseOnSend", html)
        self.assertIn("shouldAutoCollapseInline", html)
        self.assertIn("collapseUserOverridden", html)
        self.assertIn("initialSnapshot", html)
        self.assertIn("initialRequestedStage", html)
        self.assertIn("liveProject", html)
        self.assertIn("const liveStage=id=>(liveProject||project)?.stages?.find(s=>s.id===id)", html)
        self.assertIn('if(displayMode==="inline"&&project)', html)
        self.assertIn('if(displayMode==="fullscreen"){\n      following=!result?.continuation_message||sentContinuation;\n      await refresh(true);', html)
        self.assertIn('inlineConfirmed=true;', html)
        self.assertIn('if(displayMode!=="fullscreen"||viewKind!=="workbench"||!projectId)return;', html)
        self.assertIn('following=displayMode==="fullscreen"', html)
        self.assertIn('if(displayMode==="inline"){\n    if(initialRequestedStage)selected=groupOf(initialRequestedStage);\n    else if(!selected)selected=activeGroup(next);', html)
        self.assertIn(r'const m=payload.text.match(/\b(p_[a-f0-9]{8,})\b/);', html)
        self.assertIn('if(projectId){\n      if(!project&&initialized)refresh(true).catch(()=>{});\n    }else{\n      buildProjectList();\n    }', html)
        self.assertIn('if(args.project_id&&!args.target_mode&&!project&&initialized)refresh(true).catch(()=>{});', html)
        self.assertIn("return parseToolResult(parsed,depth+1)", html)
        self.assertIn('const isShotOnlyInline=displayMode==="inline"&&initialRequestedStage==="shot_script";', html)
        self.assertIn('const targetStageId=initialRequestedStage||(initialSnapshot?.kind==="workbench"?initialSnapshot.stageId:null)||selected;', html)
        self.assertIn('if(live.state==="accepted")return true;', html)
        self.assertIn("refreshChooseModePreferences", html)
        self.assertIn('callTool("dvm_set_preferences",{})', html)
        self.assertIn("live.state!==initialSnapshot.state||live.revision!==initialSnapshot.revision", html)
        self.assertIn("Math.max(44,raw)", html)
        self.assertIn(':root[data-display-mode="inline"][data-collapsed="true"]', html)
        # Topbar streamlining: theme -> 在侧边栏查看 -> 折叠卡片/展开卡片, Style/Light/Dark, no 制作设置
        self.assertIn('<option value="auto">Style</option><option value="light">Light</option><option value="dark">Dark</option>', html)
        self.assertIn("在侧边栏查看", html)
        self.assertIn("折叠卡片", html)
        self.assertIn("展开卡片", html)
        self.assertLess(html.index('id="theme"'), html.index('id="display-mode"'))
        self.assertLess(html.index('id="display-mode"'), html.index('id="toggle-collapse"'))
        self.assertIn("#display-mode{font-size:11px;padding:3px 8px;display:none}", html)
        self.assertIn(".topbar .brand,.topbar .tag,#connection,#theme,#display-mode,#toggle-collapse{white-space:nowrap;flex:none}", html)
        self.assertIn(".topbar .tag{display:none}", html)
        self.assertNotIn('<span class="tag">MCP Apps 工作台</span>', html)
        self.assertIn(".collapsed-summary[hidden]{display:none}", html)
        self.assertIn(':root[data-display-mode="inline"] .topbar{padding:0 12px;gap:8px}', html)
        self.assertIn(':root[data-display-mode="inline"][data-collapsed="true"] #connection{display:none}', html)
        self.assertIn(':root[data-display-mode="inline"][data-collapsed="true"] #theme{margin-left:auto}', html)
        self.assertIn(':root[data-display-mode="inline"] #display-mode,', html)
        self.assertNotIn("制作设置", html)
        self.assertNotIn("renderSettings", html)
        self.assertIn("args.display_mode=displayMode", html)
        # Accurate continuation/completion notifications and warning banner style
        self.assertIn('#notice.warn{background:#b45309}', html)
        self.assertIn('if(result?.next?.next_action==="completed")return "内容已保存并确认，视频交付已完成。";', html)
        self.assertIn('if(result?.next?.next_action==="paused"||project.control==="paused")return "内容已保存并确认；项目已暂停，不发送继续请求。";', html)
        self.assertIn('内容已保存并确认，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复“继续”推进下一步。', html)
        self.assertIn('修改意见已保存，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复“继续”按反馈修改。', html)
        self.assertIn('已保存默认制作方式，但未自动通知 Agent（你取消了发送或当前宿主不支持），请在对话中回复继续。', html)
        self.assertNotIn('if(project.status==="completed")return "内容已保存并确认，视频交付已完成。";', html)
        # Strict running vs ready distinction for progress ring, shot materials, and static ready placeholders
        self.assertIn('function waiting(text,spinning=true)', html)
        self.assertIn('return states.some(s=>s.state==="running");', html)
        self.assertNotIn('if(g.id===activeGroup(project)&&!states.every(s=>s.state==="accepted")', html)
        self.assertIn('const makingMaterials=shotAccepted&&material?.state==="running"&&project.control!=="paused"&&project.control!=="cancelled";', html)
        self.assertIn('const metaText=ready?s.duration_seconds+" 秒 · 素材就绪":makingMaterials?s.duration_seconds+" 秒 · 素材制作中":s.duration_seconds+" 秒";', html)
        self.assertIn('}else if(makingMaterials){\n    main.append(waiting("素材制作中，准备好后自动展示…",true));', html)
        self.assertIn('waiting("等待 Agent 开始制作（如未自动推进，请在对话中回复“继续”）",false)', html)
        self.assertIn('waiting("等待 Agent 开始合成视频（如未自动推进，请在对话中回复“继续”）",false)', html)
        self.assertIn('分镜已确认，等待 Agent 开始制作素材', html)

    def test_ensure_local_preview_auto_upgrades_stale_workbench_missing_capability(self):
        pid, clip_id, _, _ = _advance_to_delivered_video(self.core, self.root)
        stale_meta = {
            "port": 40001,
            "origin": "http://127.0.0.1:40001",
            "token": "old-tok",
            "instance": "old-inst",
            "pid": 999999,
            "review_protocol": 4,
            "media_stream_bridge": False,
            "media_stream_protocol": 0,
        }
        fresh_meta = self.server.metadata()
        stopped = []
        state = {"meta": stale_meta}

        def fake_existing(_core):
            return state["meta"]

        def fake_stop(_core, meta):
            stopped.append(meta["instance"])
            state["meta"] = None

        def fake_popen(*_args, **_kwargs):
            state["meta"] = fresh_meta
            return None

        with (
            patch("demovideo_maker.workbench.existing", side_effect=fake_existing),
            patch("demovideo_maker.workbench._stop_stale_server", side_effect=fake_stop),
            patch("demovideo_maker.workbench.subprocess.Popen", side_effect=fake_popen),
        ):
            info = ensure_local_preview(self.core, pid, asset_id=clip_id, stage="shot_script")

        self.assertEqual(stopped, ["old-inst"])
        self.assertTrue(info["available"])
        self.assertEqual(info["origin"], fresh_meta["origin"])
        self.assertIsNotNone(info["video_stream_url"])
        self.assertIn("/media-stream/", info["video_stream_url"])

    def test_skill_install_env_injection_and_update_backup(self):
        from demovideo_maker import cli
        from demovideo_maker.errors import DomainError

        skills_dir = self.root / "skills"
        skills_dir.mkdir(parents=True, exist_ok=True)
        parsed = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "skill", "install", "--to", str(skills_dir), "--ui", "mcp-apps",
        ])
        res = cli.dispatch(parsed)
        skill_md = Path(res["path"])
        self.assertTrue(skill_md.exists())
        text = skill_md.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("## Installed environment (use directly in new sessions)", text)
        self.assertIn(str(self.core.root.resolve()), text)
        self.assertFalse(res["updated"])
        self.assertIsNone(res["backup_path"])

        # Without --update, installing again raises OUTPUT_EXISTS.
        with self.assertRaises(DomainError) as ctx:
            cli.dispatch(parsed)
        self.assertEqual(ctx.exception.code, "OUTPUT_EXISTS")

        # With --update, creates a backup and updates SKILL.md cleanly.
        skill_md.write_text(text + "\n<!-- custom marker -->\n", encoding="utf-8")
        parsed_update = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "skill", "install", "--to", str(skills_dir), "--ui", "mcp-apps", "--update",
        ])
        res2 = cli.dispatch(parsed_update)
        self.assertTrue(res2["updated"])
        self.assertIsNotNone(res2["backup_path"])
        backup_file = Path(res2["backup_path"]) / "SKILL.md"
        self.assertTrue(backup_file.exists())
        self.assertIn("<!-- custom marker -->", backup_file.read_text(encoding="utf-8"))
        self.assertNotIn("<!-- custom marker -->", skill_md.read_text(encoding="utf-8"))

    def test_mcp_install_idempotent_for_copilot_vscode_codex(self):
        import tomllib
        from demovideo_maker import cli

        # 1. Copilot JSON merge + backup
        copilot_cfg = self.root / "copilot-mcp.json"
        copilot_cfg.write_text(json.dumps({"mcpServers": {"other": {"type": "local", "command": "echo"}}}), encoding="utf-8")
        p_copilot = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "copilot", "--config-path", str(copilot_cfg),
            "--csp-local-origin", "--csp-resource-domains", "blob:,data:",
        ])
        out_copilot = cli.dispatch(p_copilot)
        self.assertIsNotNone(out_copilot["backup_path"])
        self.assertTrue(Path(out_copilot["backup_path"]).exists())
        data_copilot = json.loads(copilot_cfg.read_text(encoding="utf-8"))
        self.assertIn("other", data_copilot["mcpServers"])
        dvm_c = data_copilot["mcpServers"]["demovideo-maker"]
        self.assertEqual(dvm_c["type"], "local")
        self.assertEqual(dvm_c["tools"], ["*"])
        self.assertIn("--csp-local-origin", dvm_c["args"])
        self.assertIn("blob:,data:", dvm_c["args"])

        # 2. VS Code JSON merge
        vscode_cfg = self.root / "vscode-mcp.json"
        vscode_cfg.write_text(json.dumps({"servers": {"keep": {"type": "stdio", "command": "foo"}}}), encoding="utf-8")
        p_vscode = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "vscode", "--config-path", str(vscode_cfg),
        ])
        cli.dispatch(p_vscode)
        data_vscode = json.loads(vscode_cfg.read_text(encoding="utf-8"))
        self.assertIn("keep", data_vscode["servers"])
        self.assertEqual(data_vscode["servers"]["demovideo-maker"]["type"], "stdio")

        # 3. Codex TOML append & idempotent update preserving unrelated sections
        codex_cfg = self.root / "codex-config.toml"
        codex_cfg.write_text('model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "other-bin"\nargs = ["serve"]\n', encoding="utf-8")
        p_codex1 = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "codex", "--config-path", str(codex_cfg),
        ])
        cli.dispatch(p_codex1)
        parsed1 = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
        self.assertEqual(parsed1["model"], "gpt-5")
        self.assertEqual(parsed1["mcp_servers"]["other"]["command"], "other-bin")
        self.assertTrue(parsed1["mcp_servers"]["demovideo-maker"]["enabled"])
        self.assertNotIn("--csp-local-origin", parsed1["mcp_servers"]["demovideo-maker"]["args"])

        # Re-run with CSP flag: must replace in place without duplicating header.
        p_codex2 = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "codex", "--config-path", str(codex_cfg),
            "--csp-local-origin",
        ])
        cli.dispatch(p_codex2)
        raw2 = codex_cfg.read_text(encoding="utf-8")
        self.assertEqual(raw2.count("[mcp_servers.demovideo-maker]"), 1)
        parsed2 = tomllib.loads(raw2)
        self.assertEqual(parsed2["mcp_servers"]["other"]["command"], "other-bin")
        self.assertIn("--csp-local-origin", parsed2["mcp_servers"]["demovideo-maker"]["args"])

    def test_ui_status_and_doctor_sync_with_installed_mcp_config(self):
        from demovideo_maker import cli
        from demovideo_maker.ui_config import set_ui_mode, ui_status

        set_ui_mode(self.core, "mcp-apps")
        copilot_cfg = self.root / "sync-copilot.json"
        p_install = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "copilot", "--config-path", str(copilot_cfg),
            "--csp-resource-domains", "blob:,data:",
        ])
        install_res = cli.dispatch(p_install)
        expected_args = install_res["server"]["args"]

        status = ui_status(self.core)
        self.assertEqual(status["mode"], "mcp-apps")
        self.assertEqual(status["mcp_server"]["args"], expected_args)
        self.assertEqual(status["mcp_server"]["client"], "copilot")
        self.assertEqual(status["mcp_server"]["config_path"], str(copilot_cfg.resolve()))
        self.assertIn("copilot", status["installed_clients"])

        # doctor via CLI returns the exact same synchronized mcp_server args
        p_doctor = cli.parser().parse_args(["--data-dir", str(self.core.root), "doctor"])
        doc = cli.dispatch(p_doctor)
        self.assertEqual(doc["ui"]["mcp_server"]["args"], expected_args)
        self.assertEqual(doc["ui"]["mcp_server"]["config_path"], str(copilot_cfg.resolve()))

        # Changing mode back and forth preserves installed_clients / mcp_server
        set_ui_mode(self.core, "web")
        set_ui_mode(self.core, "mcp-apps")
        self.assertEqual(ui_status(self.core)["mcp_server"]["args"], expected_args)

    def test_mcp_check_real_stdio_handshake_and_cli_dispatch(self):
        from demovideo_maker import cli
        from demovideo_maker.errors import DomainError
        from demovideo_maker.ui_config import check_mcp_server

        # Install copilot & codex configs with CSP resource domains and run real stdio handshake against both
        copilot_cfg = self.root / "check-copilot.json"
        cli.dispatch(cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "copilot", "--config-path", str(copilot_cfg),
            "--csp-resource-domains", "blob:,data:",
        ]))
        codex_cfg = self.root / "check-codex.toml"
        cli.dispatch(cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "install", "--client", "codex", "--config-path", str(codex_cfg),
            "--csp-resource-domains", "blob:,data:",
        ]))

        # CLI `mcp check --client copilot --config-path ...`
        p_check_copilot = cli.parser().parse_args([
            "--data-dir", str(self.core.root),
            "mcp", "check", "--client", "copilot", "--config-path", str(copilot_cfg), "--timeout", "15",
        ])
        res_copilot = cli.dispatch(p_check_copilot)
        self.assertTrue(res_copilot["ok"])
        self.assertEqual(res_copilot["config_path"], str(copilot_cfg.resolve()))
        self.assertIsInstance(res_copilot["server_info"], dict)
        self.assertGreater(res_copilot["tool_count"], 5)
        self.assertTrue(res_copilot["ui_resource_ok"])
        self.assertEqual(
            res_copilot["ui_meta"],
            {"prefersBorder": True, "csp": {"resourceDomains": ["blob:", "data:"]}},
        )

        # `check_mcp_server` against Codex TOML config
        res_codex = check_mcp_server(self.core, client="codex", config_path=str(codex_cfg), timeout=15.0)
        self.assertTrue(res_codex["ok"])
        self.assertEqual(res_codex["config_path"], str(codex_cfg.resolve()))
        self.assertEqual(
            res_codex["ui_meta"],
            {"prefersBorder": True, "csp": {"resourceDomains": ["blob:", "data:"]}},
        )

        # Default (no --client / --config-path) uses ui.json recorded mcp_server
        res_default = check_mcp_server(self.core, timeout=15.0)
        self.assertTrue(res_default["ok"])
        self.assertEqual(res_default["config_path"], str(codex_cfg.resolve()))

        # Missing config file raises MCP_CHECK_FAILED
        with self.assertRaises(DomainError) as ctx:
            check_mcp_server(self.core, client="copilot", config_path=str(self.root / "missing.json"))
        self.assertEqual(ctx.exception.code, "MCP_CHECK_FAILED")

    def test_ensure_local_preview_restarts_and_retries_on_404_stream_token(self):
        pid, clip_id, _, _ = _advance_to_delivered_video(self.core, self.root)
        old_meta = {
            "port": 40002,
            "origin": "http://127.0.0.1:40002",
            "token": "old-tok",
            "instance": "old-404-inst",
            "pid": 999998,
            "review_protocol": 4,
            "media_stream_bridge": True,
            "media_stream_protocol": MEDIA_STREAM_PROTOCOL,
        }
        fresh_meta = self.server.metadata()
        stopped = []
        ensure_calls = [old_meta, fresh_meta]

        def fake_ensure(_core, *, require_media_stream=False):
            return ensure_calls.pop(0)

        def fake_stop(_core, meta):
            stopped.append(meta["instance"])

        real_request_stream = __import__("demovideo_maker.workbench", fromlist=["_request_stream_url"])._request_stream_url

        def fake_request_stream(meta, project_id, asset_id):
            if meta["instance"] == "old-404-inst":
                return None, 404
            return real_request_stream(meta, project_id, asset_id)

        with (
            patch("demovideo_maker.workbench._ensure_server", side_effect=fake_ensure),
            patch("demovideo_maker.workbench._stop_stale_server", side_effect=fake_stop),
            patch("demovideo_maker.workbench._request_stream_url", side_effect=fake_request_stream),
        ):
            info = ensure_local_preview(self.core, pid, asset_id=clip_id, stage="shot_script")

        self.assertEqual(stopped, ["old-404-inst"])
        self.assertTrue(info["available"])
        self.assertEqual(info["origin"], fresh_meta["origin"])
        self.assertIsNotNone(info["video_stream_url"])
        self.assertIn("/media-stream/", info["video_stream_url"])

    def test_export_video_file_mcp_tool_and_http_endpoint(self):
        from demovideo_maker.workbench import export_video_file

        # Create a project with Chinese/English name and illegal filename characters
        pid, _, video_id, _ = _advance_to_delivered_video(
            self.core,
            self.root,
            name="DemoVideoMaker: 1分钟/产品演示? <v2>",
        )

        # 1. export_video_file copies with readable name under exports/ and preserves original asset
        exported = export_video_file(self.core, pid)
        self.assertEqual(exported["asset_id"], video_id)
        self.assertEqual(exported["filename"], "DemoVideoMaker-1分钟-产品演示-v2-demo.mp4")
        export_path = Path(exported["path"])
        self.assertTrue(export_path.is_file())
        self.assertEqual(export_path.parent, self.core.root / "projects" / pid / "exports")
        original_asset = Path(self.core.asset(pid, video_id, verify=False)["absolute_path"])
        self.assertTrue(original_asset.is_file())
        self.assertEqual(export_path.read_bytes(), original_asset.read_bytes())

        # 2. MCP tool dvm_export_video delegates to export_video_fn
        revealed_paths = []
        server = MCPServer(
            self.core,
            export_video_fn=lambda c, p, asset_id=None: (
                revealed_paths.append((p, asset_id))
                or {**export_video_file(c, p, asset_id=asset_id), "revealed": True}
            ),
        )
        tools = {t["name"]: t for t in server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        self.assertIn("dvm_export_video", tools)
        mcp_res = server.handle_request({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "dvm_export_video", "arguments": {"project_id": pid}},
        })
        self.assertFalse(mcp_res["result"]["isError"])
        mcp_data = mcp_res["result"]["structuredContent"]
        self.assertEqual(mcp_data["filename"], "DemoVideoMaker-1分钟-产品演示-v2-demo.mp4")
        self.assertTrue(mcp_data["revealed"])
        self.assertEqual(revealed_paths, [(pid, None)])

        # 3. HTTP POST /api/projects/<id>/export-video (mock reveal_in_file_manager to avoid popping Explorer)
        with patch("demovideo_maker.workbench.reveal_in_file_manager", return_value=True) as mock_reveal:
            req = urllib.request.Request(
                f"{self.server.origin}/api/projects/{pid}/export-video",
                data=json.dumps({"asset_id": video_id}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.server.token}",
                    "Origin": self.server.origin,
                },
            )
            with self.opener.open(req, timeout=5) as resp:
                http_data = json.load(resp)["data"]
        self.assertEqual(http_data["filename"], "DemoVideoMaker-1分钟-产品演示-v2-demo.mp4")
        self.assertEqual(http_data["asset_id"], video_id)
        self.assertTrue(http_data["revealed"])
        mock_reveal.assert_called_once_with(str(export_path))

        # 4. Web UI app.js has direct 导出视频 button and no 导出 Artifact 包
        web_js = (Path(__file__).resolve().parents[1] / "src" / "demovideo_maker" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("/export-video", web_js)
        self.assertIn("导出视频", web_js)
        self.assertNotIn("导出 Artifact 包", web_js)
        self.assertNotIn("video-more-menu", web_js)


class UIModeAndSkillCLITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"

    def tearDown(self):
        self.tmp.cleanup()

    def _run_cli(self, *args):
        proc = subprocess.run(
            [sys.executable, "-m", "demovideo_maker", "--data-dir", str(self.data_dir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"CLI failed: {proc.stdout}\n{proc.stderr}")
        return json.loads(proc.stdout)["data"]

    def test_init_ui_mode_and_skill_install_variants(self):
        # Default is web
        status = self._run_cli("ui", "status")
        self.assertEqual(status["mode"], "web")

        # Initialize with mcp-apps mode
        init_res = self._run_cli("init", "--ui", "mcp-apps")
        self.assertEqual(init_res["ui"]["mode"], "mcp-apps")
        self.assertIn("mcp_server", init_res["ui"])

        # mcp config outputs runnable stdio command
        cfg = self._run_cli("mcp", "config")
        self.assertEqual(cfg["name"], "demovideo-maker")
        self.assertIn("mcp", cfg["server"]["args"])
        self.assertIn("serve", cfg["server"]["args"])
        self.assertNotIn("--csp-local-origin", cfg["server"]["args"])

        # mcp config with composable CSP flags
        cfg_csp = self._run_cli(
            "mcp",
            "config",
            "--csp-local-origin",
            "--csp-resource-domains",
            "blob:,data:",
            "--csp-resource-domains",
            "blob:",
            "--csp-connect-domains",
            "https://api.example.test",
        )
        self.assertEqual(
            cfg_csp["server"]["args"][-5:],
            [
                "--csp-local-origin",
                "--csp-resource-domains",
                "blob:,data:",
                "--csp-connect-domains",
                "https://api.example.test",
            ],
        )

        # cli parser accepts identical composable CSP flags on mcp serve
        from demovideo_maker.cli import parser as cli_parser

        parsed = cli_parser().parse_args([
            "mcp",
            "serve",
            "--csp-local-origin",
            "--csp-resource-domains",
            "blob:,data:",
            "--csp-connect-domains",
            "https://api.example.test",
        ])
        self.assertTrue(parsed.csp_local_origin)
        self.assertEqual(parsed.csp_resource_domains, ["blob:,data:"])
        self.assertEqual(parsed.csp_connect_domains, ["https://api.example.test"])

        # skill path defaults to configured ui mode (mcp-apps), and can be overridden to web
        p_default = self._run_cli("skill", "path")
        self.assertEqual(p_default["ui_mode"], "mcp-apps")
        self.assertTrue(p_default["path"].endswith("SKILL_MCP_APPS.md"))

        p_web = self._run_cli("skill", "path", "--ui", "web")
        self.assertEqual(p_web["ui_mode"], "web")
        self.assertTrue(p_web["path"].endswith("SKILL.md"))

        # Install mcp-apps skill
        mcp_skills = self.root / "skills_mcp"
        mcp_skills.mkdir()
        installed_mcp = self._run_cli("skill", "install", "--to", str(mcp_skills), "--ui", "mcp-apps")
        self.assertEqual(installed_mcp["ui_mode"], "mcp-apps")
        mcp_skill_text = Path(installed_mcp["path"]).read_text(encoding="utf-8")
        self.assertIn("dvm_open_workbench", mcp_skill_text)
        self.assertIn("dvm_workbench_status", mcp_skill_text)
        self.assertFalse((Path(installed_mcp["path"]).parent / "SKILL_MCP_APPS.md").exists())

        # Install web skill independently
        web_skills = self.root / "skills_web"
        web_skills.mkdir()
        installed_web = self._run_cli("skill", "install", "--to", str(web_skills), "--ui", "web")
        self.assertEqual(installed_web["ui_mode"], "web")
        web_skill_text = Path(installed_web["path"]).read_text(encoding="utf-8")
        self.assertIn("demovideo workbench open", web_skill_text)
        self.assertFalse((Path(installed_web["path"]).parent / "SKILL_MCP_APPS.md").exists())


if __name__ == "__main__":
    unittest.main()
