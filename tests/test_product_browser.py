import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from demovideo_maker import cli, dependencies, media, product_browser
from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError
from demovideo_maker.product_browser import (
    VALID_BROWSERS,
    browser_channel,
    location,
    normalize_origin,
    open_browser,
    profile_lock,
    resolve_binding,
    status,
    stop,
)
from test_source_browser import LoginFixture


class BrowserProfileTests(unittest.TestCase):
    def test_isolated_private_profiles_and_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            first = core.create('one', 'demo')['project_id']
            second = core.create('two', 'demo')['project_id']
            path = location(core, first)
            self.assertNotEqual(path, location(core, second))
            self.assertNotIn('assets', path.parts)
            with profile_lock(path):
                with self.assertRaises(DomainError) as caught:
                    with profile_lock(path):
                        self.fail('Profile opened twice')
                self.assertEqual(caught.exception.code, 'BROWSER_BUSY')
            with profile_lock(path):
                pass
            st = status(core, first)
            self.assertEqual(st['state'], 'closed')
            self.assertIn(st['browser'], VALID_BROWSERS)
            self.assertEqual(st['profile_scope'], 'project')
            self.assertFalse(st['shared_profile'])
            self.assertEqual(stop(core, first)['state'], 'closed')

    def test_normalize_origin_and_browser_channel(self):
        self.assertEqual(normalize_origin('https://App.Example.COM:443/dashboard?tab=1#top'), 'https://app.example.com')
        self.assertEqual(normalize_origin('http://Example.com:80/a/b'), 'http://example.com')
        self.assertEqual(normalize_origin('http://localhost:3000/login'), 'http://localhost:3000')
        self.assertEqual(normalize_origin('https://portal.office.com:8443/path'), 'https://portal.office.com:8443')
        self.assertIsNone(normalize_origin(''))
        self.assertIsNone(normalize_origin('/local/repo/path'))
        self.assertIsNone(normalize_origin('file:///tmp/index.html'))

        self.assertEqual(VALID_BROWSERS, ('chromium', 'msedge', 'chrome'))
        self.assertIsNone(browser_channel('chromium'))
        self.assertEqual(browser_channel('msedge'), 'msedge')
        self.assertEqual(browser_channel('chrome'), 'chrome')
        with self.assertRaises(DomainError) as caught:
            browser_channel('firefox')
        self.assertEqual(caught.exception.code, 'INVALID_INPUT')

    def test_shared_origin_profile_across_projects_and_browser_separation(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            p1 = core.create('proj1', 'demo', source='https://portal.example.com/app/a')['project_id']
            p2 = core.create('proj2', 'demo', source='https://PORTAL.EXAMPLE.COM:443/app/b?x=1')['project_id']
            p3 = core.create('proj3', 'demo', source='https://other.example.com/app')['project_id']

            b1 = resolve_binding(core, p1)
            b2 = resolve_binding(core, p2)
            b3 = resolve_binding(core, p3)
            self.assertEqual(b1['origin'], 'https://portal.example.com')
            self.assertEqual(b1['profile_scope'], 'origin')
            self.assertEqual(b1['profile_dir'], b2['profile_dir'])
            self.assertIn('origins', Path(b1['profile_dir']).parts)
            self.assertNotEqual(b1['profile_dir'], b3['profile_dir'])
            self.assertEqual(location(core, p1), location(core, p2))

            st1 = status(core, p1)
            self.assertTrue(st1['shared_profile'])
            self.assertEqual(st1['origin'], 'https://portal.example.com')
            self.assertIn(st1['browser'], VALID_BROWSERS)

            # Different browser channels for the same origin must use distinct profile directories.
            chromium1 = resolve_binding(core, p1, browser='chromium')
            edge1 = resolve_binding(core, p1, browser='msedge')
            edge2 = resolve_binding(core, p2, browser='msedge')
            chrome1 = resolve_binding(core, p1, browser='chrome')
            self.assertEqual(edge1['profile_dir'], edge2['profile_dir'])
            self.assertNotEqual(edge1['profile_dir'], chromium1['profile_dir'])
            self.assertNotEqual(chrome1['profile_dir'], edge1['profile_dir'])
            self.assertNotEqual(chrome1['profile_dir'], chromium1['profile_dir'])
            self.assertTrue(Path(edge1['profile_dir']).name.startswith('msedge-'))
            self.assertTrue(Path(chrome1['profile_dir']).name.startswith('chrome-'))

    def test_project_scope_fresh_profile_and_legacy_compatibility(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            url = 'https://contoso.sharepoint.com/sites/demo'
            pid = core.create('sp-demo', 'demo', source=url)['project_id']

            # Seed shared origin auth to verify fresh_profile does not wipe shared origin state.
            origin_binding = resolve_binding(core, pid, browser='msedge')
            origin_dir = Path(origin_binding['profile_dir'])
            origin_dir.mkdir(parents=True, exist_ok=True)
            (origin_dir / 'auth.json').write_text('{"cookies":[]}', encoding='utf-8')

            # Seed project-isolated dir with stale auth/profile.
            project_dir = core.root / 'private-browsers' / 'projects' / pid
            (project_dir / 'profile').mkdir(parents=True, exist_ok=True)
            (project_dir / 'profile' / 'Cookies').write_text('old', encoding='utf-8')
            (project_dir / 'auth.json').write_text('{"cookies":[{"name":"old"}]}', encoding='utf-8')

            launched = {}

            def fake_popen(cmd, **kwargs):
                launched['cmd'] = cmd
                target = Path(cmd[3])
                (target / 'session.json').write_text(json.dumps({
                    'cdp_url': 'http://127.0.0.1:9999',
                    'websocket': 'ws://127.0.0.1:9999/devtools/browser/1',
                    'browser_ref': 'demovideo-browser/' + target.name,
                    'browser': cmd[5],
                }), encoding='utf-8')
                proc = mock.Mock()
                proc.poll.return_value = None
                return proc

            fake_resp = mock.MagicMock()
            fake_resp.__enter__.return_value = fake_resp
            fake_resp.read.return_value = b'{"webSocketDebuggerUrl": "ws://127.0.0.1:9999/devtools/browser/1"}'

            with mock.patch.object(product_browser.subprocess, 'Popen', side_effect=fake_popen), \
                 mock.patch.object(product_browser.urllib.request, 'urlopen', return_value=fake_resp):
                opened = open_browser(core, pid, browser='msedge', fresh_profile=True)

            self.assertEqual(opened['state'], 'open')
            self.assertEqual(opened['browser'], 'msedge')
            self.assertEqual(opened['profile_scope'], 'project')
            self.assertFalse(opened['shared_profile'])
            self.assertEqual(launched['cmd'][5], 'msedge')
            self.assertEqual(Path(launched['cmd'][3]), project_dir)
            self.assertFalse((project_dir / 'auth.json').exists())
            self.assertFalse((project_dir / 'profile').exists())
            # Shared origin auth must remain intact.
            self.assertTrue((origin_dir / 'auth.json').is_file())
            # Binding persists across subsequent calls without explicit flags.
            persisted = resolve_binding(core, pid)
            self.assertEqual(persisted['browser'], 'msedge')
            self.assertEqual(persisted['profile_scope'], 'project')

            # Legacy compatibility: project without binding file but with legacy profile/ directory.
            legacy_pid = core.create('legacy', 'demo', source='https://legacy.example.com')['project_id']
            legacy_dir = core.root / 'private-browsers' / legacy_pid
            (legacy_dir / 'profile').mkdir(parents=True, exist_ok=True)
            legacy_binding = resolve_binding(core, legacy_pid)
            self.assertEqual(Path(legacy_binding['profile_dir']), legacy_dir)
            self.assertEqual(legacy_binding['browser'], 'chromium')
            self.assertEqual(legacy_binding['profile_scope'], 'project')
            # Explicitly choosing a browser migrates off legacy path.
            upgraded = resolve_binding(core, legacy_pid, browser='msedge')
            self.assertNotEqual(Path(upgraded['profile_dir']), legacy_dir)
            self.assertEqual(upgraded['browser'], 'msedge')
            self.assertEqual(upgraded['profile_scope'], 'origin')

    def test_capture_passes_bound_browser_and_profile_to_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            pid = core.create('cap', 'demo', source='https://entra.microsoft.com')['project_id']
            binding = resolve_binding(core, pid, browser='msedge')
            product_browser._write_binding(core, pid, binding)
            script = Path(directory) / 'cap.py'
            script.write_text('def run(page, context, output_dir):\n    pass\n', encoding='utf-8')

            captured_cmd = {}

            def fake_run(cmd, stdout=None, stderr=None, timeout=None, env=None):
                captured_cmd['cmd'] = cmd
                out_dir = Path(cmd[4])
                (out_dir / 'originals').mkdir(parents=True, exist_ok=True)
                (out_dir / 'originals' / 'clip.webm').write_bytes(b'webm')
                (out_dir / 'result.png').write_bytes(b'png')
                (out_dir / 'capture.json').write_text(json.dumps({
                    'video': 'originals/clip.webm', 'width': 640, 'height': 480,
                    'duration_seconds': 1.0, 'events': [], 'partial': False,
                }), encoding='utf-8')
                return mock.Mock(returncode=0)

            with mock.patch.object(media.subprocess, 'run', side_effect=fake_run):
                media.capture(core, pid, script, width=640, height=480)

            self.assertEqual(captured_cmd['cmd'][8], binding['profile_dir'])
            self.assertEqual(captured_cmd['cmd'][9], 'msedge')

    def test_cli_browser_open_flags_and_doctor_available_browsers(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            pid = core.create('cli-test', 'demo', source='https://portal.azure.com')['project_id']
            parsed = cli.parser().parse_args([
                '--data-dir', directory, 'browser', 'open', pid,
                '--browser', 'msedge', '--profile-scope', 'project', '--fresh-profile',
            ])
            self.assertEqual(parsed.browser, 'msedge')
            self.assertEqual(parsed.profile_scope, 'project')
            self.assertTrue(parsed.fresh_profile)

            with mock.patch.object(product_browser, 'open_browser', return_value={'state': 'open', 'browser': 'msedge'}) as mocked:
                result = cli.dispatch(parsed)
            self.assertEqual(result['browser'], 'msedge')
            mocked.assert_called_once_with(
                mock.ANY, pid, browser='msedge', profile_scope='project', fresh_profile=True
            )

            # doctor() reports available_browsers in capabilities.capture
            fake_chromium = Path(directory) / 'chromium.exe'
            fake_chromium.write_text('', encoding='utf-8')

            def fake_query(_core, code):
                if 'executable_path' in code:
                    return str(fake_chromium)
                if "version('playwright')" in code:
                    return '1.65.0'
                return None

            def fake_which(name):
                return r'C:\Edge\msedge.exe' if name == 'msedge' else None

            with mock.patch.object(dependencies, 'ffmpeg', side_effect=DomainError('DEPENDENCY_MISSING', 'no ffmpeg')), \
                 mock.patch.object(dependencies, 'query', side_effect=fake_query), \
                 mock.patch.object(dependencies.shutil, 'which', side_effect=fake_which), \
                 mock.patch.object(dependencies, 'detect_available_browsers', wraps=dependencies.detect_available_browsers):
                report = dependencies.doctor(core)
            available = report['capabilities']['capture']['available_browsers']
            self.assertIn('chromium', available)
            self.assertIn('msedge', available)

    def test_on_demand_save_session_no_periodic_polling_and_cli_hooks(self):
        import inspect

        main_src = inspect.getsource(product_browser.main)
        self.assertNotIn('last_checkpoint', main_src)
        self.assertNotIn('>= 10', main_src)
        self.assertIn("path / 'save'", main_src)
        self.assertIn("path / 'stop'", main_src)

        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            pid = core.create('save-test', 'demo', source='https://app.example.com')['project_id']

            # Closed browser returns saved=False immediately.
            closed_res = product_browser.save_session(core, pid)
            self.assertEqual(closed_res['state'], 'closed')
            self.assertFalse(closed_res['saved'])

            # Open browser: save_session writes `save` signal and succeeds once main() consumes it.
            binding = resolve_binding(core, pid)
            profile_dir = Path(binding['profile_dir'])
            profile_dir.mkdir(parents=True, exist_ok=True)
            (profile_dir / 'session.json').write_text(json.dumps({
                'cdp_url': 'http://127.0.0.1:9998',
                'websocket': 'ws://127.0.0.1:9998/devtools/browser/1',
                'browser_ref': 'demovideo-browser/' + profile_dir.name,
                'browser': 'chromium',
            }), encoding='utf-8')

            consumed = threading.Event()

            def consumer():
                sig = profile_dir / 'save'
                for _ in range(100):
                    if sig.exists():
                        sig.unlink()
                        consumed.set()
                        return
                    import time
                    time.sleep(0.02)

            worker = threading.Thread(target=consumer, daemon=True)
            worker.start()
            with mock.patch.object(product_browser, '_status_for_binding', return_value={'state': 'open'}):
                open_res = product_browser.save_session(core, pid, timeout=2.0)
            worker.join(timeout=2.0)
            self.assertTrue(consumed.is_set())
            self.assertEqual(open_res['state'], 'open')
            self.assertTrue(open_res['saved'])

            # CLI `browser save` parses and dispatches to product_browser.save_session.
            parsed_save = cli.parser().parse_args(['--data-dir', directory, 'browser', 'save', pid])
            with mock.patch.object(product_browser, 'save_session', return_value={'state': 'open', 'saved': True}) as mocked_save:
                out = cli.dispatch(parsed_save)
            self.assertTrue(out['saved'])
            mocked_save.assert_called_once_with(mock.ANY, pid)

            # CLI `source report` triggers save_session automatically on success.
            report_file = Path(directory) / 'report.json'
            report_file.write_text(json.dumps({
                'state': 'ready',
                'browser_ref': 'demovideo-browser/test',
                'evidence': 'Logged in dashboard visible',
            }), encoding='utf-8')
            parsed_report = cli.parser().parse_args([
                '--data-dir', directory, 'source', 'report', pid, '--input', str(report_file),
            ])
            with mock.patch.object(product_browser, 'save_session', return_value={'state': 'open', 'saved': True}) as mocked_report_save:
                report_out = cli.dispatch(parsed_report)
            self.assertEqual(report_out['source_access']['state'], 'ready')
            mocked_report_save.assert_called_once_with(mock.ANY, pid)

    def test_default_browser_fallback_and_skip_chromium_download(self):
        with tempfile.TemporaryDirectory() as directory:
            core = Core(directory)
            pid = core.create('edge-only', 'demo', source='https://app.example.com')['project_id']

            # doctor() marks capture ready when playwright + system msedge exist without Playwright chromium.
            def fake_query(_core, code):
                if 'executable_path' in code:
                    return str(Path(directory) / 'missing-chromium.exe')
                if "version('playwright')" in code:
                    return '1.65.0'
                return None

            with mock.patch.object(dependencies, 'ffmpeg', side_effect=DomainError('DEPENDENCY_MISSING', 'no ffmpeg')), \
                 mock.patch.object(dependencies, 'query', side_effect=fake_query), \
                 mock.patch.object(dependencies, 'detect_available_browsers', return_value=['msedge']):
                report = dependencies.doctor(core)
            self.assertTrue(report['capabilities']['capture']['ready'])
            self.assertEqual(report['capabilities']['capture']['available_browsers'], ['msedge'])

            # resolve_binding falls back to msedge when chromium is unavailable.
            with mock.patch.object(product_browser, 'detect_available_browsers', return_value=['msedge']):
                binding = resolve_binding(core, pid)
            self.assertEqual(binding['browser'], 'msedge')

            # dependencies.install(['capture']) skips `playwright install chromium` when msedge is available.
            commands = []
            fake_py = Path(directory) / 'fake-python.exe'
            fake_py.write_text('', encoding='utf-8')

            def fake_call(cmd, **_kwargs):
                commands.append(cmd)
                return 0

            fake_freeze = mock.Mock(returncode=0, stdout='playwright==1.65.0\n', stderr='')

            with mock.patch.object(dependencies, 'managed_python', return_value=fake_py), \
                 mock.patch.object(dependencies, 'ffmpeg', side_effect=DomainError('DEPENDENCY_MISSING', 'no ffmpeg')), \
                 mock.patch.object(dependencies, 'query', side_effect=fake_query), \
                 mock.patch.object(dependencies, 'detect_available_browsers', return_value=['msedge']), \
                 mock.patch.object(dependencies.subprocess, 'call', side_effect=fake_call), \
                 mock.patch.object(dependencies.subprocess, 'run', return_value=fake_freeze):
                inst = dependencies.install(core, ['capture'])
            self.assertTrue(inst['skipped_chromium_download'])
            self.assertFalse(any('install' in c and 'chromium' in c for c in commands))

            # Explicit download_chromium=True forces `playwright install chromium`.
            commands.clear()
            with mock.patch.object(dependencies, 'managed_python', return_value=fake_py), \
                 mock.patch.object(dependencies, 'ffmpeg', side_effect=DomainError('DEPENDENCY_MISSING', 'no ffmpeg')), \
                 mock.patch.object(dependencies, 'query', side_effect=fake_query), \
                 mock.patch.object(dependencies, 'detect_available_browsers', return_value=['msedge']), \
                 mock.patch.object(dependencies.subprocess, 'call', side_effect=fake_call), \
                 mock.patch.object(dependencies.subprocess, 'run', return_value=fake_freeze):
                inst_forced = dependencies.install(core, ['capture'], download_chromium=True)
            self.assertFalse(inst_forced['skipped_chromium_download'])
            self.assertTrue(any('playwright' in c and 'chromium' in c for c in commands))

    @unittest.skipUnless(os.environ.get('DVM_BROWSER_TEST'), 'Opt-in real Chromium')
    def test_login_persists_from_visible_inspection_to_capture(self):
        from playwright.sync_api import sync_playwright
        from demovideo_maker.media import capture
        server = ThreadingHTTPServer(('127.0.0.1', 0), LoginFixture)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                core = Core(directory)
                url = 'http://127.0.0.1:' + str(server.server_port)
                pid = core.create('login', 'test', source=url)['project_id']
                try:
                    opened = open_browser(core, pid)
                    self.assertEqual(open_browser(core, pid)['cdp_url'], opened['cdp_url'])
                    with sync_playwright() as pw:
                        browser = pw.chromium.connect_over_cdp(opened['cdp_url'])
                        page = browser.contexts[0].pages[0]
                        page.get_by_role('button', name='Complete test login').click()
                        page.evaluate("document.cookie='test_auth=yes; path=/'; localStorage.setItem('test_auth','yes')")
                        page.evaluate("""() => new Promise((resolve, reject) => {
                            const request = indexedDB.open('auth-test', 1);
                            request.onupgradeneeded = () => request.result.createObjectStore('tokens');
                            request.onerror = reject;
                            request.onsuccess = () => {
                                const db = request.result;
                                const tx = db.transaction('tokens', 'readwrite');
                                tx.objectStore('tokens').put('yes', 'auth');
                                tx.oncomplete = () => { db.close(); resolve(); };
                            };
                        })""")
                        core.report_source_access(pid, 'ready', opened['browser_ref'], 'Synthetic user signed in')
                        # Disconnect the CDP client without closing the browser.
                    from unittest.mock import patch
                    with patch.dict(os.environ, {'DVM_TEST_PRODUCT_URL': url}):
                        try:
                            result = capture(core, pid, Path(__file__).parent / 'fixtures' / 'capture_login.py', width=640, height=480)
                        except DomainError as exc:
                            self.fail(str(exc.as_dict()))
                    self.assertTrue(Path(result['video']['absolute_path']).is_file())
                    self.assertEqual(status(core, pid)['state'], 'closed')
                    # Session-only cookies/storage also survive another browser open.
                    reopened = open_browser(core, pid)
                    with sync_playwright() as pw:
                        browser = pw.chromium.connect_over_cdp(reopened['cdp_url'])
                        page = browser.contexts[0].pages[0]
                        page.get_by_role('heading', name='Private product dashboard').wait_for()
                finally:
                    stop(core, pid)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
