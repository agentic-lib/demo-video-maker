"""Speech synthesis via isolated edge-tts worker; never imports edge_tts in main package."""

import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .core import dumps
from .dependencies import ffmpeg, query, tool_python
from .errors import DomainError, require
from .media import inspect, run

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_RATE = "+0%"
DEFAULT_PITCH = "+0Hz"
DEFAULT_VOLUME = "+0%"
_PERCENT_RE = re.compile(r"^[+-]\d+%$")
_PITCH_RE = re.compile(r"^[+-]\d+Hz$")


def _ensure_tts_ready(core):
    ok = query(core, "import edge_tts; print('ok')")
    require(ok == "ok", "DEPENDENCY_MISSING", "edge-tts is unavailable. Run demovideo install --capability tts.")


def _worker_env():
    env = os.environ.copy()
    pkg_root = str(Path(__file__).parent.parent)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = pkg_root + (os.pathsep + existing if existing else "")
    return env


def _run_worker(core, args, log_path, timeout=300):
    command = [tool_python(core), "-m", "demovideo_maker.tts_worker", *args]
    with Path(log_path).open("wb") as log:
        try:
            process = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, env=_worker_env(), shell=False)
        except subprocess.TimeoutExpired as exc:
            raise DomainError("TOOL_TIMEOUT", "TTS worker exceeded its timeout; inspect output before retry.",
                              {"log": str(log_path)}) from exc
    require(process.returncode == 0, "TTS_FAILED", "TTS synthesis failed.",
            {"exit_code": process.returncode, "log": str(log_path),
             "tail": Path(log_path).read_text(encoding="utf-8", errors="replace")[-4000:]})


def _number(value, lower, upper, label):
    require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and lower <= value <= upper,
            "INVALID_INPUT", f"{label} must be between {lower} and {upper}.")
    return float(value)


def _text(value, label="text"):
    require(isinstance(value, str) and value.strip(), "INVALID_INPUT", f"{label} must be a non-empty string.")
    return value.strip()


def _voice(value):
    require(isinstance(value, str) and value.strip(), "INVALID_INPUT", "voice must be a non-empty string.")
    return value.strip()


def _prosody(rate, pitch, volume):
    require(isinstance(rate, str) and bool(_PERCENT_RE.match(rate)), "INVALID_INPUT", "rate must look like '+0%' or '-10%'.")
    require(isinstance(pitch, str) and bool(_PITCH_RE.match(pitch)), "INVALID_INPUT", "pitch must look like '+0Hz' or '-5Hz'.")
    require(isinstance(volume, str) and bool(_PERCENT_RE.match(volume)), "INVALID_INPUT", "volume must look like '+0%' or '+10%'.")
    return rate, pitch, volume


def _try_ffmpeg(core):
    try:
        return ffmpeg(core)
    except DomainError:
        return None


def _inspect_if_possible(core, project_id, asset, has_ffmpeg):
    if not has_ffmpeg:
        return asset
    return inspect(core, project_id, asset["id"])


def _assemble_segments(executable, segment_entries, target_path, log_path):
    command = [executable, "-hide_banner", "-nostdin", "-y"]
    filter_parts = []
    labels = []
    for index, entry in enumerate(segment_entries):
        command += ["-i", entry["file_path"]]
        delay_ms = max(0, round(entry["start_seconds"] * 1000))
        filter_parts.append(
            f"[{index}:a]aformat=sample_rates=44100:channel_layouts=stereo,adelay={delay_ms}|{delay_ms}[a{index}]"
        )
        labels.append(f"[a{index}]")
    if len(segment_entries) == 1:
        filter_parts.append("[a0]anull[aout]")
    else:
        filter_parts.append(f"{''.join(labels)}amix=inputs={len(segment_entries)}:duration=longest:normalize=0[aout]")
    command += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "[aout]",
        "-c:a", "libmp3lame",
        "-b:a", "192k",
        str(target_path),
    ]
    run(command, log_path)


def voices(core, locale=None, timeout=60):
    _ensure_tts_ready(core)
    if locale is not None:
        require(isinstance(locale, str), "INVALID_INPUT", "locale must be a string.")
        locale = locale.strip() or None
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "voices.json"
        log_path = Path(tmp) / "voices.log"
        args = ["voices", str(out_path)]
        if locale:
            args.append(locale)
        _run_worker(core, args, log_path, timeout=timeout)
        data = json.loads(out_path.read_text(encoding="utf-8"))
    items = data.get("voices", [])
    return {"engine": "edge-tts", "locale": locale, "count": len(items), "voices": items}


def synthesize(core, project_id, spec):
    require(isinstance(spec, dict), "INVALID_INPUT", "TTS spec must be a JSON object.")
    has_text = "text" in spec and spec["text"] is not None
    has_segments = "segments" in spec and spec["segments"] is not None
    require(has_text != has_segments, "INVALID_INPUT", "TTS spec must provide either 'text' or 'segments', not both.")
    _ensure_tts_ready(core)

    default_voice = _voice(spec.get("voice", DEFAULT_VOICE))
    default_rate, default_pitch, default_volume = _prosody(
        spec.get("rate", DEFAULT_RATE),
        spec.get("pitch", DEFAULT_PITCH),
        spec.get("volume", DEFAULT_VOLUME),
    )
    timeout = int(_number(spec.get("timeout", 300), 10, 1800, "timeout"))
    label = spec.get("label", "")
    require(isinstance(label, str), "INVALID_INPUT", "label must be a string.")

    if has_text:
        text = _text(spec["text"], "text")
        planned = [{
            "index": 0,
            "scene_id": None,
            "text": text,
            "voice": default_voice,
            "rate": default_rate,
            "pitch": default_pitch,
            "volume": default_volume,
            "label": label.strip() or "TTS narration",
            "start_seconds": 0.0,
            "gap_seconds": 0.0,
        }]
        mode = "single"
        assemble = False
    else:
        raw_segments = spec["segments"]
        require(isinstance(raw_segments, list) and 0 < len(raw_segments) <= 200,
                "INVALID_INPUT", "segments must be a list of 1..200 items.")
        default_gap = _number(spec.get("gap_seconds", 0.0), 0.0, 60.0, "gap_seconds")
        assemble = spec.get("assemble", True)
        require(isinstance(assemble, bool), "INVALID_INPUT", "assemble must be a boolean.")
        planned = []
        for idx, seg in enumerate(raw_segments):
            require(isinstance(seg, dict), "INVALID_INPUT", f"segments[{idx}] must be an object.")
            seg_text = _text(seg.get("text"), f"segments[{idx}].text")
            seg_voice = _voice(seg.get("voice", default_voice))
            seg_rate, seg_pitch, seg_volume = _prosody(
                seg.get("rate", default_rate),
                seg.get("pitch", default_pitch),
                seg.get("volume", default_volume),
            )
            scene_id = seg.get("scene_id")
            if scene_id is not None:
                require(isinstance(scene_id, str) and scene_id.strip(), "INVALID_INPUT",
                        f"segments[{idx}].scene_id must be a non-empty string.")
                scene_id = scene_id.strip()
            start_val = seg.get("start_seconds")
            if start_val is not None:
                start_val = _number(start_val, 0.0, 3600.0, f"segments[{idx}].start_seconds")
            gap_val = _number(seg.get("gap_seconds", default_gap), 0.0, 60.0, f"segments[{idx}].gap_seconds")
            seg_label = seg.get("label")
            if seg_label is not None:
                require(isinstance(seg_label, str), "INVALID_INPUT", f"segments[{idx}].label must be a string.")
            planned.append({
                "index": idx,
                "scene_id": scene_id,
                "text": seg_text,
                "voice": seg_voice,
                "rate": seg_rate,
                "pitch": seg_pitch,
                "volume": seg_volume,
                "label": (seg_label or "").strip() or (f"TTS narration ({scene_id})" if scene_id else f"TTS segment {idx + 1}"),
                "start_seconds": start_val,
                "gap_seconds": gap_val,
            })
        mode = "segments"

    job_id, output = core.create_job(project_id, "tts_synthesize")
    try:
        ffmpeg_exe = _try_ffmpeg(core)
        has_ffmpeg = bool(ffmpeg_exe)

        worker_items = []
        for item in planned:
            filename = "narration.mp3" if mode == "single" else f"segment-{item['index']:03d}.mp3"
            out_file = output / filename
            item["output_path"] = str(out_file)
            worker_items.append({
                "index": item["index"],
                "scene_id": item["scene_id"],
                "text": item["text"],
                "voice": item["voice"],
                "rate": item["rate"],
                "pitch": item["pitch"],
                "volume": item["volume"],
                "output_path": str(out_file),
            })

        request_path = output / "worker-request.json"
        response_path = output / "worker-response.json"
        request_path.write_text(dumps({"items": worker_items}), encoding="utf-8")
        _run_worker(core, ["synthesize", str(request_path), str(response_path)], output / "tts.log", timeout=timeout)

        spec_path = output / "spec.json"
        spec_path.write_text(dumps(spec), encoding="utf-8")
        recipe = core.register_asset(project_id, spec_path, "source", "TTS synthesis spec")

        if mode == "single":
            item = planned[0]
            audio = core.register_asset(
                project_id,
                item["output_path"],
                "audio",
                item["label"],
                {
                    "tts_job": job_id,
                    "engine": "edge-tts",
                    "voice": item["voice"],
                    "rate": item["rate"],
                    "pitch": item["pitch"],
                    "volume": item["volume"],
                    "text": item["text"],
                    "source_asset_ids": [recipe["id"]],
                },
            )
            audio = _inspect_if_possible(core, project_id, audio, has_ffmpeg)
            result = {
                "mode": "single",
                "audio": audio,
                "source": recipe,
                "duration_seconds": audio["metadata"].get("duration_seconds"),
            }
            core.finish_job(job_id, result)
            return {"job_id": job_id, **result}

        segment_results = []
        assembly_inputs = []
        cursor = 0.0
        for item in planned:
            seg_asset = core.register_asset(
                project_id,
                item["output_path"],
                "audio",
                item["label"],
                {
                    "tts_job": job_id,
                    "engine": "edge-tts",
                    "scene_id": item["scene_id"],
                    "segment_index": item["index"],
                    "voice": item["voice"],
                    "rate": item["rate"],
                    "pitch": item["pitch"],
                    "volume": item["volume"],
                    "text": item["text"],
                    "source_asset_ids": [recipe["id"]],
                },
            )
            seg_asset = _inspect_if_possible(core, project_id, seg_asset, has_ffmpeg)
            seg_duration = seg_asset["metadata"].get("duration_seconds")
            if item["start_seconds"] is not None:
                resolved_start = item["start_seconds"]
            else:
                resolved_start = cursor + (item["gap_seconds"] if item["index"] > 0 else 0.0)
            cursor = max(cursor, resolved_start + (seg_duration or 0.0))
            segment_results.append({
                "index": item["index"],
                "scene_id": item["scene_id"],
                "asset_id": seg_asset["id"],
                "asset": seg_asset,
                "start_seconds": round(resolved_start, 3),
                "duration_seconds": seg_duration,
                "voice": item["voice"],
            })
            assembly_inputs.append({
                "file_path": seg_asset["absolute_path"],
                "start_seconds": resolved_start,
            })

        master = None
        if assemble and has_ffmpeg:
            master_path = output / "master.mp3"
            _assemble_segments(ffmpeg_exe, assembly_inputs, master_path, output / "assemble.log")
            master = core.register_asset(
                project_id,
                master_path,
                "audio",
                label.strip() or "TTS assembled narration",
                {
                    "tts_job": job_id,
                    "engine": "edge-tts",
                    "voice": default_voice,
                    "rate": default_rate,
                    "pitch": default_pitch,
                    "volume": default_volume,
                    "assembled": True,
                    "segment_count": len(segment_results),
                    "segments": [
                        {
                            "scene_id": s["scene_id"],
                            "asset_id": s["asset_id"],
                            "start_seconds": s["start_seconds"],
                            "duration_seconds": s["duration_seconds"],
                        }
                        for s in segment_results
                    ],
                    "source_asset_ids": [recipe["id"], *[s["asset_id"] for s in segment_results]],
                },
            )
            master = inspect(core, project_id, master["id"])

        result = {
            "mode": "segments",
            "audio": master,
            "assembled": master is not None,
            "source": recipe,
            "segments": segment_results,
            "duration_seconds": master["metadata"].get("duration_seconds") if master else None,
        }
        if assemble and master is None:
            result["assemble_skipped_reason"] = "FFmpeg is unavailable. Run demovideo install --capability media."
        core.finish_job(job_id, result)
        return {"job_id": job_id, **result}
    except BaseException as exc:
        core.finish_job(job_id, error=exc)
        raise
