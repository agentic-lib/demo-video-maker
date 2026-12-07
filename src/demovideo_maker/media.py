"""Deterministic capture/process/render operations; never calls a model."""

import json
import os
from pathlib import Path
import re
import subprocess
import zipfile

from .core import dumps
from .dependencies import ffmpeg, tool_python
from .errors import DomainError, require


def run(command, log, timeout=600):
    with Path(log).open("wb") as output:
        try:
            process = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=timeout, shell=False)
        except subprocess.TimeoutExpired as exc:
            raise DomainError("TOOL_TIMEOUT", "Tool exceeded its timeout; inspect output before retry.", {"log": str(log)}) from exc
    require(process.returncode == 0, "TOOL_FAILED", "Tool failed.",
            {"exit_code": process.returncode, "log": str(log), "tail": Path(log).read_text(encoding="utf-8", errors="replace")[-5000:]})


def inspect(core, project_id, asset_id):
    asset = core.asset(project_id, asset_id, verify=True)
    require(asset["kind"] in ("video", "audio", "image"), "INVALID_INPUT", "Only media assets can be inspected.")
    result = subprocess.run([ffmpeg(core), "-hide_banner", "-nostdin", "-v", "info",
                             "-i", asset["absolute_path"], "-f", "null", "-"],
                            capture_output=True, timeout=600, encoding="utf-8", errors="replace")
    require(result.returncode == 0, "INVALID_MEDIA", "Media cannot be decoded.", {"tail": result.stderr[-3000:]})
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    metadata = dict(asset["metadata"])
    metadata["verified_media"] = True
    metadata["has_audio"] = bool(re.search(r"Stream .*Audio:", result.stderr))
    if duration:
        metadata["duration_seconds"] = int(duration[1]) * 3600 + int(duration[2]) * 60 + float(duration[3])
    with core.transaction() as db:
        db.execute("UPDATE assets SET metadata=? WHERE id=?", (dumps(metadata), asset_id))
    return core.asset(project_id, asset_id)


def capture(core, project_id, script, width=1280, height=720, headed=False, timeout=300):
    script = Path(script).resolve()
    require(script.is_file() and script.suffix == ".py", "INVALID_INPUT", "Capture requires a local Python script defining run(page, context, output_dir).")
    require(320 <= width <= 3840 and 240 <= height <= 2160, "INVALID_INPUT", "Unsupported capture dimensions.")
    from .product_browser import resolve_binding, stop
    binding = resolve_binding(core, project_id)
    profile = Path(binding["profile_dir"])
    profile.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        profile.chmod(0o700)
    browser = binding["browser"]
    stop(core, project_id)
    job, output = core.create_job(project_id, "capture")
    try:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).parent.parent) + os.pathsep + env.get("PYTHONPATH", "")
        command = [tool_python(core), "-m", "demovideo_maker.capture_worker", str(script), str(output), str(width), str(height), "1" if headed else "0", str(profile), browser]
        with (output / "capture.log").open("wb") as log:
            p = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, env=env)
        require(p.returncode == 0, "CAPTURE_FAILED", "Capture failed; partial outputs are not registered as usable materials.",
                {"log": str(output / "capture.log"), "tail": (output / "capture.log").read_text(encoding="utf-8", errors="replace")[-4000:]})
        manifest = json.loads((output / "capture.json").read_text(encoding="utf-8"))
        video = core.register_asset(project_id, output / manifest["video"], "video",
                                    "Original browser recording", {"capture_job": job, "original": True})
        shot = core.register_asset(project_id, output / "result.png", "image", "Capture result")
        recipe = core.register_asset(project_id, script, "source", "Capture script")
        evidence = core.register_asset(project_id, output / "capture.json", "report", "Capture operations and timing")
        result = {"video": video, "preview": shot, "source": recipe, "manifest": evidence}
        core.finish_job(job, result)
        return {"job_id": job, **result}
    except BaseException as exc:
        core.finish_job(job, error=exc)
        raise


def number(value, lower, upper, label):
    import math
    require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and lower <= value <= upper,
            "INVALID_INPUT", f"{label} must be between {lower} and {upper}.")
    return value


def geometry(spec):
    width = number(spec.get("width", 1280), 16, 3840, "width")
    height = number(spec.get("height", 720), 16, 2160, "height")
    fps = number(spec.get("fps", 30), 1, 60, "fps")
    require(int(width) == width and int(height) == height and width % 2 == 0 and height % 2 == 0,
            "INVALID_INPUT", "Video dimensions must be even integers.")
    return int(width), int(height), fps


def process_material(core, project_id, spec):
    width, height, fps = geometry(spec)
    asset = core.asset(project_id, spec["source_asset_id"], verify=True)
    require(asset["kind"] == "video", "INVALID_INPUT", "Material processing requires a video asset.")
    start = number(spec.get("start", 0), 0, 86400, "start")
    duration = number(spec["duration"], 0.04, 300, "duration")
    speed = number(spec.get("speed", 1), 0.25, 4, "speed")
    verified = inspect(core, project_id, asset["id"])
    available = verified["metadata"].get("duration_seconds")
    require(available is not None and start + duration <= available + 0.05,
            "MATERIAL_TOO_SHORT", "Requested source interval exceeds available footage.")
    job, output = core.create_job(project_id, "material")
    try:
        target = output / "material.mp4"
        filters = [f"setpts=(PTS-STARTPTS)/{speed}"]
        crop = spec.get("crop")
        if crop:
            require(isinstance(crop, dict), "INVALID_INPUT", "crop must contain x/y/width/height.")
            vals = {k: number(crop[k], 0 if k in ("x", "y") else 2, 16384, "crop " + k) for k in ("x", "y", "width", "height")}
            require(all(int(v) == v for v in vals.values()), "INVALID_INPUT", "Crop coordinates must be integers.")
            filters.append(f"crop={vals['width']}:{vals['height']}:{vals['x']}:{vals['y']}")
        filters.extend([f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2", "setsar=1", f"fps={fps}"])
        run([ffmpeg(core), "-hide_banner", "-nostdin", "-y", "-ss", str(start), "-t", str(duration),
             "-i", asset["absolute_path"], "-vf", ",".join(filters), "-an", "-c:v", "libx264",
             "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(target)], output / "ffmpeg.log")
        recipe_path = output / "recipe.json"
        recipe_path.write_text(dumps(spec), encoding="utf-8")
        media = core.register_asset(project_id, target, "video", "Processed material",
            {"source_asset_id": asset["id"], "source_start": start, "source_duration": duration, "speed": speed})
        inspect(core, project_id, media["id"])
        recipe = core.register_asset(project_id, recipe_path, "source", "Material recipe")
        result = {"video": core.asset(project_id, media["id"]), "source": recipe}
        core.finish_job(job, result)
        return {"job_id": job, **result}
    except BaseException as exc:
        core.finish_job(job, error=exc)
        raise


def render(core, project_id, spec):
    width, height, fps = geometry(spec)
    clips = spec.get("clips", [])
    require(isinstance(clips, list) and 0 < len(clips) <= 100, "INVALID_INPUT", "Timeline requires 1..100 clips.")
    durations = [number(c["duration"], 0.04, 300, "clip duration") for c in clips]
    require(sum(durations) <= 300.01, "INVALID_INPUT", "Timeline exceeds 300 seconds.")
    job, output = core.create_job(project_id, "render")
    try:
        executable = ffmpeg(core)
        resolved_clips, output_offset = [], 0.0
        for index, (clip, duration) in enumerate(zip(clips, durations)):
            asset = core.asset(project_id, clip["asset_id"], verify=True)
            require(asset["kind"] in ("image", "video"), "INVALID_INPUT", "Timeline clips must be images or videos.")
            command = [executable, "-hide_banner", "-nostdin", "-y"]
            if asset["kind"] == "image":
                command += ["-loop", "1", "-framerate", str(fps)]
            else:
                start = number(clip.get("start", 0), 0, 86400, "clip start")
                inspected = inspect(core, project_id, asset["id"])
                available = inspected["metadata"].get("duration_seconds")
                require(available is not None and start + duration <= available + 0.05,
                        "MATERIAL_TOO_SHORT", "Clip exceeds available footage; do not silently freeze or loop it.")
                command += ["-ss", str(start)]
            command += ["-i", asset["absolute_path"], "-t", str(duration), "-vf",
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},setpts=PTS-STARTPTS",
                "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                str(output / f"clip-{index}.mp4")]
            run(command, output / f"clip-{index}.log")
            frames = re.findall(r"frame=\s*(\d+)", (output / f"clip-{index}.log").read_text(encoding="utf-8", errors="replace"))
            require(bool(frames), "INVALID_MEDIA", "Cannot determine rendered clip frame count.")
            actual_duration = int(frames[-1]) / fps
            visible_duration = min(actual_duration, max(0, sum(durations) - output_offset))
            if visible_duration > 0:
                resolved_clips.append({**clip, "output_start": output_offset, "output_duration": visible_duration})
            output_offset += actual_duration
        concat = output / "concat.txt"
        concat.write_text("".join(f"file 'clip-{i}.mp4'\n" for i in range(len(clips))), encoding="utf-8")
        command = [executable, "-hide_banner", "-nostdin", "-y", "-f", "concat", "-safe", "1", "-i", str(concat)]
        if spec.get("audio_asset_id"):
            audio = core.asset(project_id, spec["audio_asset_id"], verify=True)
            require(audio["kind"] == "audio", "INVALID_INPUT", "Narration track must be an audio asset.")
            command += ["-i", audio["absolute_path"], "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-af", "apad"]
        command += ["-c:v", "copy", "-t", str(sum(durations)), "-movflags", "+faststart", str(output / "video.mp4")]
        run(command, output / "render.log")
        recipe_path = output / "timeline.json"
        recipe_path.write_text(dumps(spec), encoding="utf-8")
        source = core.register_asset(project_id, recipe_path, "source", "Editable video timeline")
        dependencies = [source["id"], *[clip["asset_id"] for clip in clips]]
        if spec.get("audio_asset_id"):
            dependencies.append(spec["audio_asset_id"])
        from .chapters import chapters
        video = core.register_asset(project_id, output / "video.mp4", "video", "Demo video",
                                    {"source_asset_ids": dependencies})
        video = inspect(core, project_id, video["id"])
        measured = video['metadata']['duration_seconds']
        for clip in resolved_clips:
            clip['output_duration'] = min(clip['output_duration'], max(0, measured - clip['output_start']))
        scene_chapters = chapters(core.project(project_id),
            {"clips": [c for c in resolved_clips if c['output_duration'] > 0]}, measured)
        video['metadata']['scene_chapters'] = scene_chapters
        with core.transaction() as db:
            db.execute('UPDATE assets SET metadata=? WHERE id=?', (dumps(video['metadata']), video['id']))
        result = {"video": video, "source": source, "duration_seconds": sum(durations)}
        core.finish_job(job, result)
        return {"job_id": job, **result}
    except BaseException as exc:
        core.finish_job(job, error=exc)
        raise


def export_project(core, project_id, destination, allow_unconfirmed=False):
    p = core.project(project_id)
    final = p["stages"][-1]["content"]
    if allow_unconfirmed:
        require(bool(final and final.get("video_asset_id")), "NOT_COMPLETE", "Final video must exist before exporting artifacts.")
    else:
        require(p["status"] == "completed", "NOT_COMPLETE", "All stages must be accepted before delivery export.")
    ids = {final["video_asset_id"], *final["source_asset_ids"]}
    for stage in p["stages"]:
        if stage["id"] == "material_preparation" and stage["content"]:
            ids.update(m["asset_id"] for m in stage["content"]["materials"])
            ids.update(stage["content"].get("source_asset_ids", []))
    # Include transitive registered source dependencies, never arbitrary workspace/profile files.
    assets = {}
    pending = list(ids)
    while pending:
        asset_id = pending.pop()
        if asset_id in assets:
            continue
        asset = core.asset(project_id, asset_id, verify=True)
        assets[asset_id] = asset
        if asset["metadata"].get("source_asset_id"):
            pending.append(asset["metadata"]["source_asset_id"])
        pending.extend(asset["metadata"].get("source_asset_ids", []))
    target = Path(destination).resolve()
    require(not target.exists(), "OUTPUT_EXISTS", "Export never overwrites an existing file.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
        manifest = {"schema_version": 1, "project": {k: p[k] for k in ("id", "name", "brief")}, "stages": [], "assets": []}
        for stage in p["stages"]:
            archive.writestr(f"stages/{stage['id']}.json", dumps(stage["content"]))
            manifest["stages"].append({"id": stage["id"], "revision": stage["accepted_revision"] or stage["revision"]})
        for asset in assets.values():
            relative = f"assets/{asset['id']}/{Path(asset['absolute_path']).name}"
            archive.write(asset["absolute_path"], relative)
            manifest["assets"].append({"id": asset["id"], "path": relative, "sha256": asset["sha256"], "kind": asset["kind"]})
        archive.write(assets[final["video_asset_id"]]["absolute_path"], "video.mp4")
        archive.writestr("manifest.json", dumps(manifest))
    return {"path": str(target), "size_bytes": target.stat().st_size}
