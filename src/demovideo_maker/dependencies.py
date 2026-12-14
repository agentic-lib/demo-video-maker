"""Explicit, application-local optional dependency installation and diagnostics."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

from .errors import DomainError, require


def managed_python(core):
    root = core.root / "tools" / "python"
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def tool_python(core):
    managed = managed_python(core)
    return str(managed) if managed.is_file() else sys.executable


def query(core, code):
    try:
        result = subprocess.run([tool_python(core), "-c", code], capture_output=True, text=True, timeout=30,
                                encoding="utf-8", errors="replace")
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def ffmpeg(core):
    candidate = os.environ.get("DVM_FFMPEG") or shutil.which("ffmpeg")
    if not candidate:
        candidate = query(core, "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())")
    if candidate:
        try:
            run = subprocess.run([candidate, "-version"], capture_output=True, timeout=15)
            if run.returncode == 0:
                return str(Path(candidate).resolve())
        except (OSError, subprocess.TimeoutExpired):
            pass
    raise DomainError("DEPENDENCY_MISSING", "FFmpeg is unavailable. Run demovideo install --capability media.")


def detect_available_browsers(chromium_executable=None):
    available = []
    if chromium_executable and Path(chromium_executable).is_file():
        available.append("chromium")

    def _has_any(commands, paths):
        for cmd in commands:
            if shutil.which(cmd):
                return True
        for candidate in paths:
            if candidate and Path(candidate).is_file():
                return True
        return False

    edge_paths = []
    chrome_paths = []
    if os.name == "nt":
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pfx86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        for base in (pfx86, pf, local_app):
            if base:
                edge_paths.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
                chrome_paths.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif sys.platform == "darwin":
        edge_paths.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
        chrome_paths.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    else:
        edge_paths.extend([Path("/usr/bin/microsoft-edge"), Path("/usr/bin/microsoft-edge-stable")])
        chrome_paths.extend([Path("/usr/bin/google-chrome"), Path("/usr/bin/google-chrome-stable")])

    if _has_any(("msedge", "microsoft-edge", "microsoft-edge-stable"), edge_paths):
        available.append("msedge")
    if _has_any(("chrome", "google-chrome", "google-chrome-stable"), chrome_paths):
        available.append("chrome")
    return available


def doctor(core):
    try:
        executable = ffmpeg(core)
        media = {"ready": True, "executable": executable}
    except DomainError as exc:
        media = {"ready": False, "error": str(exc)}
    playwright_version = query(core, "from importlib.metadata import version; print(version('playwright'))")
    browser = query(core, "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()")
    available_browsers = detect_available_browsers(browser)
    capture = {"ready": bool(playwright_version and available_browsers), "browser": browser,
               "available_browsers": available_browsers,
               "python": tool_python(core),
               "package_version": playwright_version}
    tts_version = query(core, "import edge_tts; from importlib.metadata import version; print(version('edge-tts'))")
    tts = {"ready": bool(tts_version), "engine": "edge-tts", "python": tool_python(core),
           "package_version": tts_version}
    result = {"python": sys.executable, "python_version": sys.version.split()[0], "data_dir": str(core.root),
              "capabilities": {"workflow": {"ready": True}, "media": media, "capture": capture, "render": media.copy(), "tts": tts}}
    return result


def install(core, capabilities, *, download_chromium=False):
    require(set(capabilities) <= {"capture", "media", "render", "tts"}, "INVALID_INPUT", "Unknown capability.")
    interpreter = managed_python(core)
    if not interpreter.exists():
        venv.EnvBuilder(with_pip=True).create(interpreter.parent.parent)
    packages = []
    if set(capabilities) & {"media", "render"}:
        packages.append("imageio-ffmpeg>=0.6,<0.7")
    if "capture" in capabilities:
        packages.append("playwright>=1.65,<2")
    if "tts" in capabilities:
        packages.append("edge-tts>=6.1,<8")
    if packages:
        command = [str(interpreter), "-m", "pip", "install", "--only-binary=:all:", *packages]
        print("Installing: " + " ".join(command), file=sys.stderr)
        code = subprocess.call(command, stdout=sys.stderr, stderr=sys.stderr)
        require(code == 0, "INSTALL_FAILED", "Dependency installer failed. Re-run doctor for details.", {"command": command, "exit_code": code})
    skipped_chromium_download = False
    if "capture" in capabilities:
        chromium_exe = query(core, "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()")
        available_browsers = detect_available_browsers(chromium_exe)
        if available_browsers and not download_chromium:
            skipped_chromium_download = True
            print(f"Reusing existing browser(s) {available_browsers}; skipping Playwright Chromium download.", file=sys.stderr)
        else:
            command = [str(interpreter), "-m", "playwright", "install", "chromium"]
            print("Installing: " + " ".join(command), file=sys.stderr)
            code = subprocess.call(command, stdout=sys.stderr, stderr=sys.stderr)
            require(code == 0, "INSTALL_FAILED", "Dependency installer failed. Re-run doctor for details.", {"command": command, "exit_code": code})
    report = doctor(core)
    if "capture" in capabilities:
        report["skipped_chromium_download"] = skipped_chromium_download
    snapshot = subprocess.run([str(interpreter), "-m", "pip", "freeze", "--all"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=30)
    report["installed_packages"] = snapshot.stdout.splitlines() if snapshot.returncode == 0 else []
    (core.root / "dependencies.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
