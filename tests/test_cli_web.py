import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from demovideo_maker.core import Core
from demovideo_maker.workbench import WorkbenchServer
from test_workflow import ANALYSIS


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def cli(self, *args, payload=None):
        result = subprocess.run([sys.executable, "-m", "demovideo_maker", "--data-dir", self.temp.name, *args],
            input=json.dumps(payload) if payload is not None else None, capture_output=True, text=True, encoding="utf-8")
        return result.returncode, json.loads(result.stdout)

    def test_json_round_trip_and_resume(self):
        code, result = self.cli("project", "create", "--name", "中文项目", "--brief", "制作演示")
        self.assertEqual(code, 0)
        pid = result["data"]["project_id"]
        _, task = self.cli("stage", "claim", pid, "product_analysis")
        code, submitted = self.cli("stage", "submit", task["data"]["execution_id"], "--input", "-", payload=ANALYSIS)
        self.assertEqual(code, 0)
        self.assertEqual(submitted["data"]["next"]["next_action"], "review")
        _, state = self.cli("workflow", "next", pid)
        self.assertEqual(state["data"]["next_action"], "review")
        self.assertFalse((Path(self.temp.name) / "workbench.json").exists())

    def test_errors_are_json_and_nonzero(self):
        code, result = self.cli("stage", "confirm", "p_missing")
        self.assertEqual(code, 2)
        self.assertFalse(result["ok"])

    def test_web_access_cli_reports_login_and_ready(self):
        _, result = self.cli("project", "create", "--name", "Web", "--brief", "Demo", "--source", "https://product.example")
        pid = result["data"]["project_id"]
        _, result = self.cli("workflow", "next", pid)
        self.assertEqual(result["data"]["next_action"], "inspect_source")
        code, result = self.cli("stage", "claim", pid, "product_analysis")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["error"]["code"], "SOURCE_NOT_READY")
        code, result = self.cli("source", "report", pid, "--input", "-", payload={
            "state": "login_required", "browser_ref": "visible/tab", "evidence": "Login blocks UI"})
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["next_action"], "await_login")
        _, result = self.cli("source", "report", pid, "--input", "-", payload={
            "state": "ready", "browser_ref": "visible/tab", "evidence": "Product UI accessible"})
        self.assertEqual(result["data"]["next_action"], "execute")

    def test_control_command(self):
        _, result = self.cli("project", "create", "--name", "A", "--brief", "B")
        code, result = self.cli("project", "control", result["data"]["project_id"], "--action", "pause")
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["next_action"], "paused")


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(self.temp.name)
        self.pid = self.core.create("Test", "A video")["project_id"]
        task = self.core.claim(self.pid, "product_analysis")
        self.revision = self.core.submit(task["execution_id"], ANALYSIS)["revision"]
        self.server = WorkbenchServer(self.core)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, body=None, auth=True, origin=None, extra=None):
        headers = {}
        if auth:
            headers["Authorization"] = "Bearer " + self.server.token
        if body is not None:
            headers.update({"Content-Type": "application/json", "Origin": origin or self.server.origin})
        if extra:
            headers.update(extra)
        request = urllib.request.Request(self.server.origin + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            return self.opener.open(request, timeout=5)
        except urllib.error.HTTPError as error:
            return error

    def test_unauthorized_data_and_cross_origin_writes_denied(self):
        with self.request("/api/projects/" + self.pid, auth=False) as response:
            self.assertEqual(response.status, 401)
        with self.request("/api/session", {}, origin="https://evil.example") as response:
            self.assertEqual(response.status, 403)

    def test_invalid_host_denied(self):
        with self.request("/health", extra={"Host": "evil.example"}) as response:
            self.assertEqual(response.status, 403)

    def test_edit_confirm_and_cli_share_state(self):
        route = "/api/projects/" + self.pid + "/stages/product_analysis/"
        with self.request(route+"save", {"base_revision": self.revision, "content": {**ANALYSIS, "summary": "Edited in web"}}) as response:
            self.assertEqual(response.status, 200)
            revision = json.load(response)["data"]["revision"]
        with self.request(route+"confirm", {"revision": self.revision}) as response:
            self.assertEqual(response.status, 409)
        with self.request(route+"confirm", {"revision": revision}) as response:
            self.assertEqual(response.status, 200)
        core = Core(self.temp.name)
        task = core.claim(self.pid, "story_design")
        self.assertEqual(task["artifacts"]["product_analysis"]["summary"], "Edited in web")

    def test_media_range_and_html_source_not_executable(self):
        source = Path(self.temp.name) / "test.html"
        source.write_text("<script>alert(1)</script>")
        asset = self.core.register_asset(self.pid, source, "source")
        route = "/api/projects/"+self.pid+"/assets/"+asset["id"]
        with self.request(route, extra={"Range": "bytes=0-6"}) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.read(), b"<script")
            self.assertEqual(response.headers["Content-Type"], "application/octet-stream")
            self.assertEqual(response.headers["Content-Disposition"], "attachment")

    def test_static_page_and_no_path_traversal(self):
        with self.request("/projects/" + self.pid, auth=False) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"DemoVideoMaker", response.read())
        with self.request("/../app.sqlite", auth=False) as response:
            self.assertEqual(response.status, 404)


if __name__ == "__main__":
    unittest.main()
