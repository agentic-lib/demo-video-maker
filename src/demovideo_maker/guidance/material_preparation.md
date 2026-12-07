# Capture and material preparation

Use capture run with the project's existing browser profile from browser open.
The CLI closes the inspection window before reopening that profile for recording;
do not start an unrelated browser context or request a second login by default.
If the site itself has expired authentication, reopen browser open and ask for
login there. Never record the credential entry or register private profile files.

Adapted from DemoVideo material-preparation v3.9.0. The specialized method is
retained; obsolete internal prepare_material_tasks/complete_work calls are replaced
by this CLI's execution/submission contract, without requiring subagents.

Read every scene's current recording_script and direction. Match required proof
against the claim's material_plan. Preserve reusable_materials for unchanged
scenes and prepare pending_scene_ids, then submit the complete current mapping.
This phase shares the 分镜与素材 workbench with shot_script: the existing page
shows waiting until assets arrive. Do not create another material review page.
Single-scene edits invalidate only matching scene reuse; unrelated footage should
not be re-recorded unless its actual media is unusable or the upstream context changed.
Match required proof
against existing same-project originals and their real operation timings. Prefer
direct reuse, then reversible processing, and capture only missing/unusable actions.
Do not repeat successful writes or re-record an entire workflow to repair an encode.
Keep failed takes separate from usable originals. Static screenshots do not prove
continuous actions, and a convenient recording must not dictate the story.

Prepare starting state and resolve semantic controls before capture. The actual
take retains input, decisive action, execution onset and stable readable result.
Use real readiness conditions. Do not hide a prepared result as newly generated,
remove essential product latency as a performance claim, or substitute a mock of
the Agent/CLI interaction that is itself the demonstrated capability.

Plan by true producer/consumer dependencies and shared physical capture targets,
not blindly one worker per shot. Recording and processing are separate operations.
Independent processing can overlap only within resource limits; uncertain writes
are inspected rather than retried. The initial CLI runs each media call synchronously;
do not claim a distributed scheduler exists or spawn subagents without permission.

The capture command runs a trusted Python script defining run(page, context,
output_dir), using Playwright sync API. It owns context closure so video is flushed,
and registers the original, final still, operation/timing manifest and source script.
Inspect actual outcome and frames before claiming a take is usable. Credentials,
cookies and authenticated profiles are not deliverable source assets.

For editing retain source start/end, speed and output-time mapping. Choose a
consistent output fps. Preserve aspect ratio; deliberate crop or aspect-preserving
placement is acceptable, geometric stretching is not. Motion, highlights and
camera cues must follow real semantic intervals and remain stable during reading.
Do not claim unimplemented native effects from the simple FFmpeg processor.
Author richer visuals separately when required, preserving editable sources.

Save materials as scene_id → registered image/video asset_id mappings plus
source_start and notes. Every current scene needs a usable material. Keep originals,
recipes, operation manifests and editable sources as source_asset_ids. The report
states actual tools, provenance, source/output timing, limitations and unresolved gaps.
