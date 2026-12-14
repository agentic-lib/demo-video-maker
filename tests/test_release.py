"""Exercise the actual INITIALIZE.md installer; pass a built wheel for the release smoke test."""

import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import venv


ROOT = Path(__file__).resolve().parents[1]
WHEEL = None


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="release test ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.data = self.home / "data"
        self.script = self.home / "install.py"
        doc = (ROOT / "INITIALIZE.md").read_text(encoding="utf-8")
        self.script.write_text(doc.split("```python\n")[1].split("```")[0], encoding="utf-8")
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), PYTHONNOUSERSITE="1")
        self.env.pop("PYTHONPATH", None)

    def install(self, tag, assets, payload=b""):
        release = {"tag_name": tag, "draft": False, "prerelease": False, "assets": assets}
        responses = [io.BytesIO(json.dumps(release).encode()), io.BytesIO(payload)]
        with patch("urllib.request.urlopen", side_effect=responses) as get, \
                patch.object(sys, "argv", [str(self.script), str(self.data)]), \
                patch.dict(os.environ, self.env, clear=True):
            runpy.run_path(str(self.script))
        self.assertEqual(get.call_args_list[0].args[0],
                         "https://api.github.com/repos/agentic-lib/demo-video-maker/releases/latest")
        self.assertEqual(get.call_args_list[1].args[0],
                         f"https://github.com/agentic-lib/demo-video-maker/releases/download/{tag}/{assets[0]['name']}")

    def test_missing_or_corrupt_asset_stops_before_installation(self):
        self.data.mkdir()
        marker = self.data / "preferences.json"
        marker.write_bytes(b"original")
        asset = {"name": "demovideo_maker-1.2.3-py3-none-any.whl", "state": "uploaded"}
        for assets, reason in [([], "missing"), ([asset], "missing"),
                               ([dict(asset, digest="sha256:" + "0" * 64)], "mismatch")]:
            with self.subTest(assets=assets), self.assertRaisesRegex(SystemExit, reason):
                self.install("v1.2.3", assets, b"corrupt")
            self.assertEqual(list(self.data.iterdir()), [marker])
            self.assertEqual(marker.read_bytes(), b"original")

    def run_cli(self, cli, *args):
        proc = subprocess.run([cli, "--data-dir", self.data, *args], cwd=self.home, env=self.env,
                              capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)["data"]

    def test_wheel_upgrade_without_source(self):
        if not WHEEL:
            self.skipTest("Pass a release wheel to tests/test_release.py")
        payload = WHEEL.read_bytes()
        tag = "v" + WHEEL.name.split("-")[1]
        asset = {"name": WHEEL.name, "state": "uploaded", "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}
        legacy = self.data / "repo"
        shutil.copytree(ROOT / "src" / "demovideo_maker", legacy / "src" / "demovideo_maker",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "pyproject.toml", legacy)
        bin_dir = "Scripts" if os.name == "nt" else "bin"
        exe = "demovideo.exe" if os.name == "nt" else "demovideo"
        python = "python.exe" if os.name == "nt" else "python"
        old = legacy / ".venv" / bin_dir
        venv.create(old.parent, with_pip=True)
        subprocess.run([old / python, "-m", "pip", "install", "-q", "-e", legacy],
                       cwd=self.home, env=self.env, check=True)
        pid = self.run_cli(old / exe, "project", "create", "--name", "Existing", "--brief", "Demo")["project_id"]
        self.run_cli(old / exe, "preferences", "set", "--default-mode", "automatic")
        skills = self.home / "skills"
        config = ["--client", "copilot", "--config-path", self.home / "config.json"]
        self.run_cli(old / exe, "skill", "install", "--to", skills)
        self.run_cli(old / exe, "mcp", "install", *config)
        self.install(tag, [asset], payload)
        self.assertTrue((old / exe).is_file())
        shutil.rmtree(legacy)

        runtime = self.data / "runtime" / tag / bin_dir
        cli = runtime / exe
        self.run_cli(cli, "init", "--client", "auto", "--ui", "mcp-apps")
        self.assertEqual(self.run_cli(cli, "preferences", "show")["default_mode"], "automatic")
        self.run_cli(cli, "stage", "claim", pid, "product_analysis")
        skill = self.run_cli(cli, "skill", "install", "--to", skills, "--ui", "mcp-apps", "--update")
        self.assertTrue(Path(skill["backup_path"]).is_dir())
        self.assertIn(str(cli), Path(skill["path"]).read_text(encoding="utf-8"))
        self.run_cli(cli, "mcp", "install", *config)
        check = self.run_cli(cli, "mcp", "check", *config)
        self.assertEqual(Path(check["command"]), runtime / python)
        self.assertTrue(check["ui_resource_ok"])
        self.assertEqual(Path(self.run_cli(cli, "doctor")["python"]), runtime / python)
        subprocess.run([runtime / python, "-I", "-c", """
from pathlib import Path
import sys
import demovideo_maker
from demovideo_maker import stages
root = Path(demovideo_maker.__file__).parent
assert root.is_relative_to(sys.prefix)
for resource in ('web/index.html', 'web/app.js', 'web/style.css', 'host_codex.mjs',
                 'agent_skill/agents/openai.yaml', 'agent_skill/SKILL.md'):
    assert (root / resource).read_bytes()
assert stages.guidance('product_analysis', 1) and stages.guidance('product_analysis', 2)
"""], cwd=self.home, env=self.env, check=True)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].endswith(".whl"):
        WHEEL = Path(sys.argv.pop()).resolve()
    unittest.main()
