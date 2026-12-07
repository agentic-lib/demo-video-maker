# Final composition and delivery

Adapted from DemoVideo video-production v1.1.0.

Implement the accepted storyboard using actual prepared media. Do not invent a
separate audit/scoring phase. Show cause, meaningful operation and result, not just
finished screens under generic narration. A cut from mocked input to genuine output
does not establish real conversational execution. Preserve concept/mock context.

Use source/output timing maps.
For workbench chapter navigation, include scene_id on each rendered timeline clip.
For external composition, submit scene_chapters entries with scene_id, start_seconds
and duration_seconds measured in the final output (not source offsets or planned
storyboard durations). Update this mapping after every recut; preserve repeated
scene occurrences separately. These positions let users jump to a scene below the player.

Fit narration to meaningful actions; a needed action
missing from material is a gap to repair, not something voiceover can prove. Do not
repeat/clone frames to hit the target or speed everything until it becomes unreadable.
Purposeful reading holds are valid. Update audio, subtitle, highlight and camera
cues after every timing change, keeping one primary focus at a time.

The built-in renderer supports normalized image/video clips, hard cuts and an
optional complete audio track (`audio_asset_id`). DemoVideoMaker also provides
built-in speech synthesis via `demovideo tts` (powered by `edge-tts`): use
`demovideo tts voices [--locale <prefix>]` to pick a voice and
`demovideo tts synthesize <project-id> --spec <spec.json>` to generate either a
single narration track or scene-aligned multi-segment narration (with automatic
FFmpeg master-track assembly ready for `video render`'s `audio_asset_id` or custom
composition). If `demovideo doctor` reports `tts` is not ready, install it first
with `demovideo install --capability tts`. The built-in renderer still does not
implement arbitrary captions, motion graphics or focus effects. Use agent-authored
local composition sources and available authorized tools for requirements beyond
that renderer; register and decode-check the resulting video through media inspect.
Do not silently drop narration, captions or required effects when the selected path
lacks them.

Inspect the actual sequence and action boundaries, not only isolated stills. Fix
blank frames and temporal jumps. Check legibility and whether a new viewer can
understand capabilities through visible actions. Codec validity is not semantic QA.

Submit video_asset_id, source_asset_ids and concrete rebuild_instructions. The
validated video is delivered immediately, including in interactive mode: the CLI
returns completed, not another confirmation boundary. Show the delivered video;
do not ask the user to confirm or continue. Scoped feedback reopens the relevant
work, and each validated replacement is delivered immediately again. The
final media must have passed the CLI's actual decode check. Preserve timeline,
captions/audio if used, and executable sources. Local delivery is not authorization
to publish externally. Export includes only explicitly registered deliverables and
their registered source dependencies, never the entire workspace or browser profile.
