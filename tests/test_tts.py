import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

from demovideo_maker import cli, dependencies, tts, tts_worker
from demovideo_maker.core import Core
from demovideo_maker.errors import DomainError


class TTSDependenciesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(self.temp.name)

    def test_doctor_reports_tts_capability_ready_and_missing(self):
        def fake_query_missing(_core, code):
            return None

        with mock.patch.object(dependencies, "ffmpeg", side_effect=DomainError("DEPENDENCY_MISSING", "no ffmpeg")), \
             mock.patch.object(dependencies, "query", side_effect=fake_query_missing):
            report = dependencies.doctor(self.core)
        self.assertIn("tts", report["capabilities"])
        self.assertEqual(report["capabilities"]["tts"]["ready"], False)
        self.assertEqual(report["capabilities"]["tts"]["engine"], "edge-tts")
        self.assertIsNone(report["capabilities"]["tts"]["package_version"])
        self.assertTrue(report["capabilities"]["tts"]["python"])

        def fake_query_ready(_core, code):
            if "edge_tts" in code:
                return "7.2.3"
            return None

        with mock.patch.object(dependencies, "ffmpeg", side_effect=DomainError("DEPENDENCY_MISSING", "no ffmpeg")), \
             mock.patch.object(dependencies, "query", side_effect=fake_query_ready):
            report = dependencies.doctor(self.core)
        self.assertTrue(report["capabilities"]["tts"]["ready"])
        self.assertEqual(report["capabilities"]["tts"]["engine"], "edge-tts")
        self.assertEqual(report["capabilities"]["tts"]["package_version"], "7.2.3")

    def test_install_validates_and_installs_tts_in_managed_python(self):
        with self.assertRaises(DomainError) as ctx:
            dependencies.install(self.core, ["unknown_cap"])
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")

        called_commands = []

        def fake_call(cmd, stdout=None, stderr=None):
            called_commands.append(cmd)
            return 0

        fake_freeze = mock.Mock(returncode=0, stdout="edge-tts==7.2.3\n")
        fake_report = {"capabilities": {"tts": {"ready": True, "engine": "edge-tts", "package_version": "7.2.3"}}}

        managed = dependencies.managed_python(self.core)
        managed.parent.mkdir(parents=True, exist_ok=True)
        managed.write_text("", encoding="utf-8")

        with mock.patch.object(dependencies.subprocess, "call", side_effect=fake_call), \
             mock.patch.object(dependencies.subprocess, "run", return_value=fake_freeze), \
             mock.patch.object(dependencies, "doctor", return_value=fake_report):
            result = dependencies.install(self.core, ["tts"])

        self.assertEqual(len(called_commands), 1)
        self.assertEqual(called_commands[0][0], str(managed))
        self.assertIn("pip", called_commands[0])
        self.assertTrue(any(arg.startswith("edge-tts") for arg in called_commands[0]))
        self.assertEqual(result["installed_packages"], ["edge-tts==7.2.3"])


class TTSWorkerTests(unittest.TestCase):
    def test_worker_voices_and_synthesize_with_stub_edge_tts(self):
        class FakeCommunicate:
            def __init__(self, text, voice, rate="+0%", pitch="+0Hz", volume="+0%"):
                self.payload = {"text": text, "voice": voice, "rate": rate, "pitch": pitch, "volume": volume}

            async def save(self, path):
                Path(path).write_bytes(b"ID3" + json.dumps(self.payload, ensure_ascii=False).encode("utf-8"))

        async def fake_list_voices():
            return [
                {"ShortName": "en-US-AriaNeural", "Name": "Aria", "Locale": "en-US", "Gender": "Female", "FriendlyName": "Aria", "Status": "GA", "VoiceTag": {}},
                {"ShortName": "zh-CN-XiaoxiaoNeural", "Name": "Xiaoxiao", "Locale": "zh-CN", "Gender": "Female", "FriendlyName": "Xiaoxiao", "Status": "GA", "VoiceTag": {}},
            ]

        fake_mod = types.SimpleNamespace(Communicate=FakeCommunicate, list_voices=fake_list_voices)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            voices_out = tmp_path / "voices.json"
            with mock.patch.dict(sys.modules, {"edge_tts": fake_mod}), \
                 mock.patch.object(sys, "argv", ["tts_worker.py", "voices", str(voices_out), "zh-CN"]):
                tts_worker.main()
            voices_data = json.loads(voices_out.read_text(encoding="utf-8"))
            self.assertEqual(len(voices_data["voices"]), 1)
            self.assertEqual(voices_data["voices"][0]["short_name"], "zh-CN-XiaoxiaoNeural")
            self.assertEqual(voices_data["voices"][0]["locale"], "zh-CN")
            self.assertEqual(voices_data["voices"][0]["gender"], "Female")

            req_path = tmp_path / "req.json"
            res_path = tmp_path / "res.json"
            mp3_path = tmp_path / "out.mp3"
            req_path.write_text(json.dumps({
                "items": [{
                    "index": 0,
                    "scene_id": "s1",
                    "text": "你好世界",
                    "voice": "zh-CN-XiaoxiaoNeural",
                    "rate": "+5%",
                    "pitch": "+0Hz",
                    "volume": "+0%",
                    "output_path": str(mp3_path),
                }]
            }), encoding="utf-8")
            with mock.patch.dict(sys.modules, {"edge_tts": fake_mod}), \
                 mock.patch.object(sys, "argv", ["tts_worker.py", "synthesize", str(req_path), str(res_path)]):
                tts_worker.main()
            self.assertTrue(mp3_path.is_file())
            res_data = json.loads(res_path.read_text(encoding="utf-8"))
            self.assertEqual(res_data["items"][0]["index"], 0)
            self.assertGreater(res_data["items"][0]["size_bytes"], 0)


class TTSSynthesizeAndCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core = Core(self.temp.name)
        self.pid = self.core.create("TTS Demo", "Narration test")["project_id"]

    def _fake_inspect(self, durations_by_index):
        counter = {"n": 0}

        def _inspect(core, project_id, asset_id):
            asset = core.asset(project_id, asset_id)
            meta = dict(asset["metadata"])
            idx = counter["n"]
            counter["n"] += 1
            meta["verified_media"] = True
            meta["has_audio"] = True
            meta["duration_seconds"] = durations_by_index[idx] if idx < len(durations_by_index) else 1.5
            with core.transaction() as db:
                db.execute("UPDATE assets SET metadata=? WHERE id=?", (json.dumps(meta), asset_id))
            return core.asset(project_id, asset_id)

        return _inspect

    def _fake_worker_synthesize(self, _core, args, _log_path, timeout=300):
        self.assertEqual(args[0], "synthesize")
        req = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        out_items = []
        for item in req["items"]:
            p = Path(item["output_path"])
            p.write_bytes(b"FAKE_MP3_" + item["text"].encode("utf-8"))
            out_items.append({"index": item["index"], "output_path": str(p), "size_bytes": p.stat().st_size})
        Path(args[2]).write_text(json.dumps({"items": out_items}), encoding="utf-8")

    def test_missing_edge_tts_raises_dependency_missing(self):
        with mock.patch.object(tts, "query", return_value=None):
            with self.assertRaises(DomainError) as ctx1:
                tts.voices(self.core)
            self.assertEqual(ctx1.exception.code, "DEPENDENCY_MISSING")
            self.assertIn("demovideo install --capability tts", str(ctx1.exception))

            with self.assertRaises(DomainError) as ctx2:
                tts.synthesize(self.core, self.pid, {"text": "Hello"})
            self.assertEqual(ctx2.exception.code, "DEPENDENCY_MISSING")
            self.assertIn("demovideo install --capability tts", str(ctx2.exception))

    def test_single_segment_synthesis_persists_job_and_asset(self):
        with mock.patch.object(tts, "query", return_value="ok"), \
             mock.patch.object(tts, "_run_worker", side_effect=self._fake_worker_synthesize), \
             mock.patch.object(tts, "_try_ffmpeg", return_value="/usr/bin/ffmpeg"), \
             mock.patch.object(tts, "inspect", side_effect=self._fake_inspect([2.75])):
            result = tts.synthesize(self.core, self.pid, {
                "text": "欢迎观看产品演示",
                "voice": "zh-CN-XiaoxiaoNeural",
                "rate": "+5%",
                "pitch": "+0Hz",
                "volume": "+0%",
                "label": "Intro narration",
            })

        self.assertEqual(result["mode"], "single")
        self.assertEqual(result["duration_seconds"], 2.75)
        audio = result["audio"]
        self.assertEqual(audio["kind"], "audio")
        self.assertEqual(audio["label"], "Intro narration")
        self.assertEqual(audio["metadata"]["voice"], "zh-CN-XiaoxiaoNeural")
        self.assertEqual(audio["metadata"]["rate"], "+5%")
        self.assertEqual(audio["metadata"]["duration_seconds"], 2.75)
        self.assertTrue(audio["metadata"]["verified_media"])

        job = self.core.job(result["job_id"])
        self.assertEqual(job["kind"], "tts_synthesize")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(job["result"]["audio"]["id"], audio["id"])

    def test_multi_segment_synthesis_with_alignment_and_assembly(self):
        captured_ffmpeg_cmd = []

        def fake_run(cmd, log_path, timeout=600):
            captured_ffmpeg_cmd.append(cmd)
            Path(cmd[-1]).write_bytes(b"FAKE_MASTER_MP3")

        with mock.patch.object(tts, "query", return_value="ok"), \
             mock.patch.object(tts, "_run_worker", side_effect=self._fake_worker_synthesize), \
             mock.patch.object(tts, "_try_ffmpeg", return_value="/usr/bin/ffmpeg"), \
             mock.patch.object(tts, "inspect", side_effect=self._fake_inspect([1.8, 2.2, 6.2])), \
             mock.patch.object(tts, "run", side_effect=fake_run):
            result = tts.synthesize(self.core, self.pid, {
                "voice": "zh-CN-XiaoxiaoNeural",
                "rate": "+0%",
                "segments": [
                    {"scene_id": "s1", "text": "第一镜旁白", "start_seconds": 0.0},
                    {"scene_id": "s2", "text": "第二镜旁白", "start_seconds": 4.0, "voice": "zh-CN-YunxiNeural", "rate": "+10%"},
                ],
                "assemble": True,
            })

        self.assertEqual(result["mode"], "segments")
        self.assertTrue(result["assembled"])
        self.assertEqual(result["duration_seconds"], 6.2)
        self.assertEqual(len(result["segments"]), 2)
        self.assertEqual(result["segments"][0]["scene_id"], "s1")
        self.assertEqual(result["segments"][0]["start_seconds"], 0.0)
        self.assertEqual(result["segments"][0]["duration_seconds"], 1.8)
        self.assertEqual(result["segments"][1]["scene_id"], "s2")
        self.assertEqual(result["segments"][1]["start_seconds"], 4.0)
        self.assertEqual(result["segments"][1]["duration_seconds"], 2.2)
        self.assertEqual(result["segments"][1]["voice"], "zh-CN-YunxiNeural")

        master = result["audio"]
        self.assertEqual(master["kind"], "audio")
        self.assertTrue(master["metadata"]["assembled"])
        self.assertEqual(master["metadata"]["segment_count"], 2)
        self.assertEqual(len(master["metadata"]["source_asset_ids"]), 3)

        self.assertEqual(len(captured_ffmpeg_cmd), 1)
        filter_arg = captured_ffmpeg_cmd[0][captured_ffmpeg_cmd[0].index("-filter_complex") + 1]
        self.assertIn("adelay=0|0", filter_arg)
        self.assertIn("adelay=4000|4000", filter_arg)
        self.assertIn("amix=inputs=2:duration=longest:normalize=0", filter_arg)

    def test_multi_segment_sequential_gap_and_no_ffmpeg_fallback(self):
        with mock.patch.object(tts, "query", return_value="ok"), \
             mock.patch.object(tts, "_run_worker", side_effect=self._fake_worker_synthesize), \
             mock.patch.object(tts, "_try_ffmpeg", return_value=None):
            result = tts.synthesize(self.core, self.pid, {
                "voice": "en-US-AriaNeural",
                "gap_seconds": 0.5,
                "segments": [
                    {"scene_id": "s1", "text": "First"},
                    {"scene_id": "s2", "text": "Second"},
                ],
                "assemble": True,
            })

        self.assertFalse(result["assembled"])
        self.assertIsNone(result["audio"])
        self.assertIn("FFmpeg", result["assemble_skipped_reason"])
        self.assertEqual(len(result["segments"]), 2)
        self.assertEqual(result["segments"][0]["start_seconds"], 0.0)
        self.assertEqual(result["segments"][1]["start_seconds"], 0.5)

    def test_worker_failure_marks_job_failed(self):
        with mock.patch.object(tts, "query", return_value="ok"), \
             mock.patch.object(tts, "_run_worker", side_effect=DomainError("TTS_FAILED", "boom")):
            with self.assertRaises(DomainError) as ctx:
                tts.synthesize(self.core, self.pid, {"text": "fail me"})
        self.assertEqual(ctx.exception.code, "TTS_FAILED")
        with self.core.connect() as db:
            row = db.execute("SELECT kind, state, error FROM jobs WHERE project_id=?", (self.pid,)).fetchone()
        self.assertEqual(row["kind"], "tts_synthesize")
        self.assertEqual(row["state"], "failed")
        self.assertIn("boom", row["error"])

    def test_spec_validation_rejects_bad_inputs(self):
        with mock.patch.object(tts, "query", return_value="ok"):
            for bad in (
                {},
                {"text": "a", "segments": [{"text": "b"}]},
                {"text": "   "},
                {"text": "ok", "rate": "fast"},
                {"text": "ok", "pitch": "+5%"},
                {"text": "ok", "volume": "100"},
                {"segments": []},
            ):
                with self.assertRaises(DomainError) as ctx:
                    tts.synthesize(self.core, self.pid, bad)
                self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_cli_parser_and_dispatch_for_tts_and_capabilities(self):
        p = cli.parser()
        a_init = p.parse_args(["init", "--install", "media", "tts"])
        self.assertEqual(a_init.install, ["media", "tts"])

        a_inst = p.parse_args(["install", "--capability", "tts"])
        self.assertEqual(a_inst.capability, ["tts"])

        a_voices = p.parse_args(["--data-dir", self.temp.name, "tts", "voices", "--locale", "zh-CN"])
        with mock.patch.object(tts, "voices", return_value={"engine": "edge-tts", "locale": "zh-CN", "count": 1, "voices": [{"short_name": "zh-CN-XiaoxiaoNeural"}]}) as mock_voices:
            out = cli.dispatch(a_voices)
        mock_voices.assert_called_once()
        self.assertEqual(out["count"], 1)

        spec_file = Path(self.temp.name) / "spec.json"
        spec_file.write_text(json.dumps({"text": "hello", "voice": "en-US-AriaNeural"}), encoding="utf-8")
        a_synth = p.parse_args(["--data-dir", self.temp.name, "tts", "synthesize", self.pid, "--spec", str(spec_file)])
        with mock.patch.object(tts, "synthesize", return_value={"job_id": "job_1", "mode": "single"}) as mock_synth:
            out = cli.dispatch(a_synth)
        mock_synth.assert_called_once()
        self.assertEqual(out["job_id"], "job_1")


if __name__ == "__main__":
    unittest.main()
