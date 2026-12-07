"""Runs an explicitly supplied, trusted agent-authored script. NOT an OS sandbox."""

import json
from pathlib import Path
import runpy
import sys
import time


def main():
    from playwright.sync_api import sync_playwright

    from .product_browser import browser_channel, profile_lock, restore, save
    script, output, width, height, headed, profile, *rest = sys.argv[1:]
    browser = rest[0] if rest else "chromium"
    channel = browser_channel(browser)
    profile = Path(profile)
    output = Path(output)
    start = time.monotonic()
    events = []
    launch_kwargs = {
        "headless": headed != "1",
        "viewport": {"width": int(width), "height": int(height)},
        "record_video_dir": str(output / "originals"),
        "record_video_size": {"width": int(width), "height": int(height)},
    }
    if channel is not None:
        launch_kwargs["channel"] = channel
    with profile_lock(profile), sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(str(profile / 'profile'), **launch_kwargs)
        restore(context, profile)
        context.expose_binding("dvmRecordEvent", lambda source, data: events.append({"seconds": round(time.monotonic() - start, 3), **data}))
        context.add_init_script("""
            document.addEventListener('click', e => window.dvmRecordEvent({type:'click',x:e.clientX,y:e.clientY}), true);
        """)
        page = context.pages[0] if context.pages else context.new_page()
        page.on("framenavigated", lambda frame: events.append({"seconds": round(time.monotonic() - start, 3), "type": "navigation", "url": frame.url.split('?')[0].split('#')[0]}))
        try:
            namespace = runpy.run_path(script, run_name="dvm_capture_script")
            namespace["run"](page, context, output)
            page.screenshot(path=str(output / "result.png"))
        finally:
            try:
                save(context, profile)
            finally:
                context.close()
        video = page.video.path()
    (output / "capture.json").write_text(json.dumps({"video": Path(video).relative_to(output).as_posix(),
        "width": int(width), "height": int(height), "duration_seconds": round(time.monotonic() - start, 3),
        "events": events, "partial": False}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
