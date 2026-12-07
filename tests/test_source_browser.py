"""Opt-in visible-browser login handoff against a synthetic local product."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import tempfile
import threading
import unittest

from demovideo_maker.core import Core


class LoginFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        content = b"""<!doctype html><html><body><main></main><script>
        function render() {
          document.querySelector('main').innerHTML = sessionStorage.getItem('demo-login')
            ? '<h1>Private product dashboard</h1>'
            : '<h1>Sign in to view the product</h1><button>Complete test login</button>';
          const button = document.querySelector('button');
          if (button) button.onclick = () => { sessionStorage.setItem('demo-login','yes'); render(); };
        }
        render();
        </script></body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


@unittest.skipUnless(os.environ.get("DVM_BROWSER_TEST"), "Requires opt-in Playwright browser tests")
class SourceBrowserTests(unittest.TestCase):
    def test_visible_browser_login_and_analysis_use_same_session(self):
        from playwright.sync_api import sync_playwright
        server = ThreadingHTTPServer(("127.0.0.1", 0), LoginFixture)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory, sync_playwright() as pw:
                core = Core(directory)
                url = "http://127.0.0.1:" + str(server.server_port) + "/product"
                pid = core.create("Login fixture", "Demo", source=url, mode="automatic")["project_id"]
                self.assertEqual(core.next_action(pid)["next_action"], "inspect_source")
                browser = pw.chromium.launch(headless=False)
                try:
                    page = browser.new_page()
                    page.goto(url)
                    page.get_by_role("heading", name="Sign in to view the product").wait_for()
                    core.report_source_access(pid, "login_required", "visible-fixture/tab-1", "Sign-in page blocks product UI")
                    self.assertEqual(Core(directory).next_action(pid)["next_action"], "await_login")
                    # Simulate the user completing login in the opened browser, no credentials used.
                    page.get_by_role("button", name="Complete test login").click()
                    page.reload()
                    page.get_by_role("heading", name="Private product dashboard").wait_for()
                    core.report_source_access(pid, "ready", "visible-fixture/tab-1", "Authenticated product dashboard observed in same tab")
                    task = core.claim(pid, "product_analysis")
                    self.assertEqual(task["source"], page.url)
                    self.assertTrue({"audiences", "communication_goal", "presentation_mode"}.issubset(task["output_schema"]["required"]))
                    self.assertEqual(core.project(pid)["source_access"]["browser_ref"], "visible-fixture/tab-1")
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
