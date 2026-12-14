---
name: demo-video-maker
description: Make or revise a demo video for a local project using the DemoVideoMaker CLI, with browser-based review and direct editing of stage artifacts. Use when asked to produce a product demonstration video or continue an existing DemoVideoMaker project.
---

# Demo Video Maker

You are the creative and execution agent. The CLI has no embedded model. It owns
workflow state, artifact versions, dependencies and deterministic media operations.
The user edits and confirms in an on-demand local web workbench, not by repeating
edits in chat. Do not start a second production agent or maintain another workflow.

## Setup and project selection

- Run `demovideo doctor`. For a fresh installation use `demovideo init --client auto`.
  For an existing installation use `demovideo client setup --type auto` from the host.
  Initialization selects an adapter, not a global target conversation. Each project
  is bound when its workbench is opened from the actual host conversation.
  Missing optional tools are explicit capability gaps. With authorization install
  only needed capabilities using `demovideo install --capability capture --capability media --capability tts`.
- If the command is unavailable, install this package into a user-controlled
  Python 3.11+ environment. Do not invent a remote service or require MCP.
- Before creating a project, check `demovideo preferences show`. If `default_mode` is
  `null` (first-time use), ask the user whether they prefer step-by-step review
  (`interactive`) or one-click generation (`automatic`), and save it with
  `demovideo preferences set --default-mode <interactive|automatic>`. On subsequent
  projects, omit `--mode` so `demovideo project create` automatically reuses the saved
  preference. Never treat host/agent `autopilot` mode (or automated continuation turns)
  as a signal to switch DemoVideoMaker's review mode. Respect an existing project's
  current mode; `demovideo project update` only updates the brief in the same mode and
  rejects direct mode changes (`MODE_CHANGE_REQUIRES_CONFIRMATION`). If the user
  explicitly asks to change their global default review policy or default workbench
  display mode (`fullscreen` / `inline`), update it via `demovideo preferences set`.
- Create with `demovideo project create --name ... --brief ... --source ...`.
  If the user provides a product Web URL, set that URL as source so the browser
  access gate is persisted; do not hide it only in the brief or replace it with the CLI repo.
  `--request-id` makes creation retries safe.
- Resume by project ID, or use `demovideo project list` and disambiguate if needed.
  Never recreate an existing project merely because the conversation changed.

All result stdout is one JSON envelope: `ok/data` or `ok/error`. Failures exit
nonzero. Input files are UTF-8 JSON; `--input -` or `--spec -` reads stdin.
Logs and installer progress use stderr. Use `--data-dir` before the command, or
`DVM_DATA_DIR`, consistently for the same project.

## Execute to the next interaction boundary

1. Call `demovideo workflow next <project-id>`. Treat its answer as authoritative.
   For `inspect_source`, always launch a standalone visible window with
   `demovideo browser open <project-id> [--browser chromium|msedge|chrome]`.
   Check `capabilities.capture.available_browsers` from `demovideo doctor` and choose
   `--browser` based on the product URL and site requirements: prefer `--browser msedge`
   for Microsoft/Entra/Office/SharePoint/enterprise SSO or Edge-only sites,
   `--browser chrome` when Chrome-specific behavior is needed, and `--browser chromium`
   for general web apps. Attach the host browser tools to the returned `cdp_url` and
   inspect that visible window. Do not use the client-embedded review browser for
   product login.
   By default (`profile_scope="origin"`), projects targeting the same product origin
   with the same browser channel automatically share a local persistent login profile
   (`shared_profile: true`), so users do not need to log in again for each new project
   on the same product. Only pass `--fresh-profile` (or `--profile-scope project`) when
   the user explicitly asks to switch accounts or start a clean login.
   Inspection and `capture run` reuse the exact same bound browser channel and profile,
   preserving cookies, localStorage, IndexedDB and sessionStorage. Capture closes the
   inspection window cleanly and relaunches that profile with video enabled.
   Do not copy credentials manually or ask for login twice by switching browsers.
   A closed inspection window can be reopened with the same command; status is
   available via `demovideo browser status <project-id>`. If the host cannot attach
   to CDP directly, use the returned `controller_python` with Playwright
   `chromium.connect_over_cdp(cdp_url)` for inspection. Disconnect the controller
   afterwards; do not call browser.close on the attached inspection browser.
   If neither route works, explain the gap; do not use a different profile.
   Inspect the actual page and report using
   `demovideo source report <project-id> --input <file>`; JSON keys are
   `state` (`ready` or `login_required`),
   `browser_ref` (non-secret tab/session reference), and `evidence` (actual observation).
   If protected content requires login, report `login_required`, show the open
   browser and ask the user to log in there, then end the turn. Do not ask for
   passwords, MFA codes or cookies in chat. This applies even in automatic mode.
   For `await_login`, on the user's return inspect the same session; report ready
   only after access is verified. If the session was lost, open a visible browser
   again and recheck. If no controllable visible browser is available, stop and
   explain the capability gap; do not claim completed product analysis.
2. For `execute`, run `demovideo stage claim <project-id> <stage>`. Read all
   returned guidance, current confirmed inputs, previous output and requested change.
   Before claiming product_analysis for a Web source whose access is already ready,
   verify that the referenced visible browser session is still accessible. If it
   expired, report login_required and repeat the user login handoff before claiming.
   A returned output template is a shape, not an already recommended choice.
   New projects have five internal execution stages but only four workbench steps:
   产品分析、故事大纲、分镜与素材、视频制作. Product analysis includes the complete feature
   catalog, recommended selection, product users, video audience, communication
   goal and presentation mode in one artifact and one review page. Do not add a
   separate feature-selection review. Story design reads the confirmed analysis.
   Existing workflow-v1 projects retain their original definitions and history;
   follow their returned state/schema instead of recreating or silently migrating them.
3. Perform the stage yourself using the guidance and available tools. Write files
   in the supplied execution directory. Register deliverables with `asset add`.
   Do not claim product execution from mock surfaces or still screenshots.
4. Save the structured output to a JSON file and run
   `demovideo stage submit <execution-id> --input <file>`. Submission validates
   actual versions, schema and media references. For long work, renew ownership
   with `stage heartbeat <execution-id>`. Use `stage fail ... --message ...`
   when abandoning an attempt. Never silently replay an uncertain external write.
5. Read the next action. For `review`, call
   `demovideo workbench open <project-id> --stage <stage>`, show the local link,
   using `--theme dark` or `--theme light` when the client's actual theme is known;
   otherwise leave auto to follow the embedded browser color preference. Codex
   workbench open now opens the right-side client panel itself; do not also call
   a browser opener or open a second tab when presentation.state is sent.
   If embedded opening is unavailable, use the host's panel tool on the returned
   URL; do not launch an external browser for review. This does not change the
   separate requirement for a visible product browser during source/login inspection.
   and stop this turn without polling or waiting. Opening from Codex desktop binds
   the project to the current conversation. If the returned host state is ready,
   the user clicks “保存、确认并继续” once; the workbench saves, confirms, and sends
   a continuation message to that conversation. Do not request a second chat reply.
   If unavailable/manual/unsupported, clearly explain that manual chat continuation
   is needed. Codex IPC is experimental; Copilot has no verified adapter yet.
   On a continuation message, reread workflow next; a delivery receipt is not proof
   of stage execution. After a client restart reopen from the intended conversation.
   Do not bypass review by writing SQLite or invoking private web endpoints.
   shot_script and material_preparation share the same workbench page. First
   confirm the shot data, then execute material_preparation from workflow next.
   Leave the existing page open while it shows waiting; its data refreshes by itself.
   On material review, do not open a separate materials page or ask for chat edits:
   the user previews each scene in 分镜与素材, can edit and remake one scene, then
   confirms there to start video production. Keep video loading in that same panel.
   A material claim returns material_plan: reuse its reusable_materials, rebuild
   pending_scene_ids only, and submit a complete mapping. Verify actual media.
   For scoped video feedback, claim returns requested_change; honor scope and keep
   other scenes unchanged for single-scene requests. Do not remake all footage.
6. In automatic mode, continue through successive `execute` actions without
   opening intermediate pages. On `completed` show the delivery workbench and
   export if requested. Automatic review policy is not blanket permission for
   login, payments, external writes, arbitrary installation or distribution.

For `running`, inspect whether the existing execution is still active; do not
claim or duplicate it. For paused/cancelled/blocked, explain the required action.
A stopped workbench does not stop CLI workflows. A machine restart preserves
revisions, approvals and project policy; inspect interrupted execution before retry.
If the former executor is gone but its lease is still active, inspect external
state, then use `demovideo stage recover <project> <stage> --reason ...`. This fences
the old submission; it does not kill a script or undo an external write.

## Media execution

- Capture: `demovideo capture run <project-id> --script <capture.py>`. The trusted
  Python script defines `run(page, context, output_dir)` using Playwright sync API.
  The CLI owns context/recording cleanup, preserves originals and operation timing,
  and returns registered video, screenshot, script and manifest asset IDs.
- Processing: `demovideo material process <project-id> --spec <recipe.json>`.
  Recipe keys: `source_asset_id, start, duration, speed, width, height, fps`;
  optional `crop` has `x,y,width,height`. Audio is deliberately removed from
  processed visual clips; keep audio separately. Timing is source-time before speed.
- Speech synthesis (TTS): `demovideo tts voices [--locale <prefix>]` lists available
  `edge-tts` voices. `demovideo tts synthesize <project-id> --spec <spec.json>`
  synthesizes either a single track (`text, voice, rate, pitch, volume, label`) or
  scene-aligned multi-segment narration (`voice, segments: [{scene_id, text, start_seconds, ...}], assemble`),
  registers audio assets with measured durations, and when `assemble` is true and
  FFmpeg is available builds a complete master track ready for `video render`'s
  `audio_asset_id`. Install with `demovideo install --capability tts` if `doctor`
  reports `tts` is not ready.
- Rendering: `demovideo video render <project-id> --spec <timeline.json>`.
  Timeline keys: `width,height,fps,clips`; each clip has `asset_id,start,duration`.
  Optional `audio_asset_id` supplies a full-length audio track (including master
  narration from `demovideo tts synthesize`). The built-in renderer supports hard
  cuts and aspect-preserving placement, not automatic captions, focus effects or
  arbitrary motion graphics. For richer authored visuals, prepare real media
  through authorized local tools and register it.
- Validate externally rendered video with `demovideo media inspect <project> <asset>`
  before final submission. Preserve source/recipe assets and rebuild instructions.

## User changes and recovery

For an explicit chat edit, read `project show` and submit a full updated artifact
using `stage edit ... --base-revision <current> --input <file>`. For creative
feedback use `stage regenerate ... --base-revision <current> --feedback ...`,
then execute the returned task. Both routes use the same core as web editing.
An edit is not an approval. Never overwrite a conflict; reload and reconcile.

The initial implementation conservatively invalidates all downstream stage
acceptances after an upstream change, while retaining every revision and asset.
Reuse valid media rather than re-recording blindly. Capture scripts execute with
the user's process permissions: this is not an OS security sandbox. Do not put
credentials or browser profiles into source assets or delivery exports.
