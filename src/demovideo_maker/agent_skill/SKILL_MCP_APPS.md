---
name: demo-video-maker
description: Make or revise a demo video for a local project using the DemoVideoMaker CLI, with MCP Apps UI review and direct editing of stage artifacts. Use when asked to produce a product demonstration video or continue an existing DemoVideoMaker project.
---

# Demo Video Maker (MCP Apps UI Mode)

You are the creative and execution agent. The CLI has no embedded model. It owns
workflow state, artifact versions, dependencies and deterministic media operations.
The user edits and confirms inside the DemoVideoMaker MCP Apps UI (`dvm_open_workbench`),
not by repeating edits in chat. Do not start a second production agent or maintain
another workflow.

## Setup and project selection

- Run `demovideo doctor`. For a fresh installation use `demovideo init --ui mcp-apps`.
  To switch an existing installation to MCP Apps mode use `demovideo ui setup --mode mcp-apps`.
  Register the MCP server shown by `demovideo mcp config` in your host MCP configuration.
  **CSP allowlist vs. card playback priority**: the workbench card has a built-in
  4-tier automatic playback fallback (local HTTP Range stream → MCP chunked `blob:` →
  `data:` → external browser preview link). When configuring `demovideo mcp serve`
  (or generating config via `demovideo mcp config`), pass **all** playback channels
  permitted by the current host's MCP Apps CSP policy using composable flags—do not
  configure only one channel:
  - `--csp-local-origin`: dynamically add the exact local loopback origin
    (`http://127.0.0.1:<port>`) to `ui.csp.resourceDomains` and `connectDomains`;
  - `--csp-resource-domains <list>`: add comma-separated or repeated scheme/origin
    entries to `ui.csp.resourceDomains` (e.g. `--csp-resource-domains blob:,data:`);
  - `--csp-connect-domains <list>`: add comma-separated or repeated origin entries
    to `ui.csp.connectDomains`.
  For example, if the host allows both local loopback and `blob:`/`data:`, pass
  `--csp-local-origin --csp-resource-domains blob:,data:`; if the host blocks
  loopback but allows `blob:`/`data:`, pass `--csp-resource-domains blob:,data:`;
  if the host rejects declaring those entries in `ui.csp`, omit all CSP flags.
  This guarantees that if host policy later disables one channel, the card falls
  back seamlessly to other permitted channels.
  Missing optional tools are explicit capability gaps. With authorization install
  only needed capabilities using `demovideo install --capability capture --capability media --capability tts`.
- Before creating a project, check `demovideo preferences show`.
  - **First-time use (`default_mode` is `null`)**: call the lightweight MCP Apps tool
    `dvm_choose_review_mode` (passing optional `project_name`, `source`, `brief`) to
    render an inline choice card（「逐步骤审阅」vs「一键成片」）and end the turn without
    asking the user to type their choice in chat. When the user clicks a choice, the card
    saves `default_mode` via `dvm_set_preferences`, sends a concise continuation message,
    and auto-collapses.
  - **New projects after `default_mode` is set**: always create the project using the
    saved preference by omitting `--mode` on `demovideo project create`.
    - **Never treat host/agent `autopilot` mode (or automated/empty continuation turns) as
      a signal to switch DemoVideoMaker's review mode**—`autopilot` is the agent's own
      runtime setting, not a DemoVideoMaker mode preference.
    - If the user's explicit request for this new project differs from their saved
      `default_mode` preference (for example, saved preference is `interactive` but the
      user explicitly asks for one-click video without step-by-step review, or vice versa),
      create the project with the saved preference first, then call
      `dvm_choose_review_mode` with `project_id`, `target_mode`, and `reason` to show the
      project-scoped inline confirmation card, and **end the turn before executing stages**.
      While this confirmation card is pending, `next_action` returns `confirm_mode_change`
      and `stage claim` is blocked (`MODE_CHANGE_PENDING`), so automated continuations
      cannot start executing stages before the user clicks Switch or Keep. Clicking Switch
      updates **only that project's mode** (global `preferences` remain unchanged); clicking
      Keep consumes the pending request without changing mode. If the card was lost or
      closed before the user clicked, re-calling `dvm_choose_review_mode(project_id,
      target_mode, reason)` supersedes the old request and shows a fresh card.
  - **Existing projects**: respect the project's current `mode` and do not repeatedly
    prompt to switch modes. Direct mode changes via `demovideo project update` or
    `dvm_update_settings` are rejected (`MODE_CHANGE_REQUIRES_CONFIRMATION`); if the user
    explicitly asks to switch an existing project's mode (`interactive` ↔ `automatic`),
    call `dvm_choose_review_mode(project_id=..., target_mode=..., reason=...)` and wait
    for the user to click the card. Switching a project's mode never auto-confirms stages
    already in `awaiting_review`.
  - Only when the user explicitly asks to change their **global** default review policy
    or default workbench display mode (`fullscreen` / `inline`), update it via
    `demovideo preferences set [--default-mode ...] [--display-mode ...]`.
- Create with `demovideo project create --name ... --brief ... --source ...`.
  If the user provides a product Web URL, set that URL as source so the browser
  access gate is persisted; do not hide it only in the brief or replace it with the CLI repo.
  `--request-id` makes creation retries safe.
- Resume by project ID, or use `demovideo project list` and disambiguate if needed.
  Never recreate an existing project merely because the conversation changed.

All CLI result stdout is one JSON envelope: `ok/data` or `ok/error`. Failures exit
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
   inspect that visible window.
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
   Inspect the actual page and report using
   `demovideo source report <project-id> --input <file>`; JSON keys are
   `state` (`ready` or `login_required`),
   `browser_ref` (non-secret tab/session reference), and `evidence` (actual observation).
   If protected content requires login, report `login_required`, then call the
   lightweight MCP Apps tool `dvm_open_login_gate` with `project_id` (and optional
   `url`, `browser`, `reason`) to render an inline login confirmation card
   （「已完成登录，继续」/「不需要登录，直接继续」）and end the turn without asking
   the user to manually type "已登录" in chat. Do not ask for passwords, MFA codes
   or cookies in chat. This applies even in automatic mode.
   For `await_login`, on the user's return (or when the card notifies you), inspect
   the same session; report ready only after access is verified (or proceed on the
   unauthenticated surface if the user chose "不需要登录，直接继续").
2. For `execute`, run `demovideo stage claim <project-id> <stage>`. Read all
   returned guidance, current confirmed inputs, previous output and requested change.
   Before claiming product_analysis for a Web source whose access is already ready,
   verify that the referenced visible browser session is still accessible.
   A returned output template is a shape, not an already recommended choice.
   New projects have five internal execution stages but only four workbench steps:
   产品分析、故事大纲、分镜与素材、视频制作.
3. Perform the stage yourself using the guidance and available tools. Write files
   in the supplied execution directory. Register deliverables with `asset add`.
   Do not claim product execution from mock surfaces or still screenshots.
4. Save the structured output to a JSON file and run
   `demovideo stage submit <execution-id> --input <file>`. Submission validates
   actual versions, schema and media references. For long work, renew ownership
   with `stage heartbeat <execution-id>`. Use `stage fail ... --message ...`
   when abandoning an attempt.
5. Read the next action. For `review`, first call the lightweight MCP tool
   `dvm_workbench_status` with `project_id` and `stage` to check whether a
   side-panel (`fullscreen`) workbench card is currently open for this project:
   - If `already_open_in_side_panel` is `true`, do **NOT** call
     `dvm_open_workbench` again (the open side-panel workbench automatically
     refreshes and switches to `stage`). Briefly tell the user in chat that the
     side-panel workbench has been updated to the target stage, and stop this
     turn without polling or waiting.
   - If `already_open_in_side_panel` is `false` (no side panel is open), call
     `dvm_open_workbench` with **only `project_id` and `stage`** — do **NOT**
     pass `display_mode` (unless the user explicitly asks to force `inline` or
     `fullscreen` for this turn). Let the server decide automatically from the
     saved `preferred_display_mode` preference (auto-expanding the side panel
     once on first use or when `fullscreen` is preferred, and opening as a
     compact inline card when `inline` is preferred). Stop this turn without
     polling or waiting. Users can fold/expand an inline card（「折叠卡片」/
     「展开卡片」）or click「在侧边栏查看」to switch into side-panel mode; once
     confirmed and sent, an inline card auto-collapses cleanly. Confirmation and
     change submission automatically remember whether the user prefers
     `fullscreen` or `inline` (`preferred_display_mode`).
   The user edits and clicks “确认并继续” / “保存、确认并继续” inside the MCP Apps UI;
   the UI commits through Core and sends a continuation message back to this chat
   via `ui/message`. On receiving a continuation message, reread `demovideo workflow next`.
   - All video previews (both scene clips in 分镜与素材 and the final video in
     视频制作) use the card's built-in 4-tier automatic playback fallback:
     local `127.0.0.1` HTTP Range stream (`dvm_ensure_local_preview` + `/media-stream/<token>`)
     → MCP chunked `blob:` (`dvm_read_asset_chunk`) → `data:` URL → external
     “点击打开本地预览” link, while keeping editing, remake, and scoped-change
     controls unchanged. Configure `demovideo mcp serve` with all CSP channels
     the current host allows (`--csp-local-origin`, `--csp-resource-domains`,
     `--csp-connect-domains`) so fallback remains resilient to host policy changes.
   - If the MCP server is not connected in the current host, you may fall back to
     `demovideo workbench open <project-id> --stage <stage>`.
6. In automatic mode, continue through successive `execute` actions without
   opening intermediate pages. On `completed`, first call `dvm_workbench_status` for
   `video_production`; only call `dvm_open_workbench` (passing only `project_id` and
   `stage`, omitting `display_mode`) if `already_open_in_side_panel` is `false`,
   then export if requested. Automatic review policy is not blanket permission for
   login, payments, external writes, arbitrary installation or distribution.

For `running`, inspect whether the existing execution is still active; do not
claim or duplicate it. For paused/cancelled/blocked, explain the required action.
If the former executor is gone but its lease is still active, inspect external
state, then use `demovideo stage recover <project> <stage> --reason ...`.

## Media execution

- Capture: `demovideo capture run <project-id> --script <capture.py>`. The trusted
  Python script defines `run(page, context, output_dir)` using Playwright sync API.
- Processing: `demovideo material process <project-id> --spec <recipe.json>`.
  Recipe keys: `source_asset_id, start, duration, speed, width, height, fps`;
  optional `crop` has `x,y,width,height`.
- Speech synthesis (TTS): `demovideo tts voices [--locale <prefix>]` lists available
  `edge-tts` voices. `demovideo tts synthesize <project-id> --spec <spec.json>`
  synthesizes a single track or scene-aligned multi-segment narration (with FFmpeg
  master assembly ready for `video render`'s `audio_asset_id`). Install with
  `demovideo install --capability tts` if `doctor` reports `tts` is not ready.
- Rendering: `demovideo video render <project-id> --spec <timeline.json>`.
  Timeline keys: `width,height,fps,clips`; optional `audio_asset_id`.
- Validate externally rendered video with `demovideo media inspect <project> <asset>`
  before final submission. Preserve source/recipe assets and rebuild instructions.

## User changes and recovery

For an explicit chat edit, read `project show` and submit a full updated artifact
using `stage edit ... --base-revision <current> --input <file>`. For creative
feedback use `stage regenerate ... --base-revision <current> --feedback ...`,
then execute the returned task. Both routes use the same Core as the MCP Apps UI
and the Web workbench. An edit is not an approval. Never overwrite a conflict;
reload and reconcile.
