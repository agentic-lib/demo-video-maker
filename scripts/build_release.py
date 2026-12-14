"""Build and check one release wheel without publishing it."""

import hashlib
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile


def build(tag):
    root = Path(__file__).resolve().parents[1]
    project = root / "pyproject.toml"
    package = root / "src" / "demovideo_maker"
    version = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or tag != f"v{version}" or \
            runpy.run_path(str(package / "__init__.py"))["__version__"] != version:
        sys.exit("Release tag, project version and __version__ must agree")
    output = root / "dist" / f"demovideo_maker-{version}-py3-none-any.whl"
    with tempfile.TemporaryDirectory() as directory:
        # Never pick up stale build/lib or egg-info from another release.
        stage = Path(directory)
        shutil.copy(project, stage)
        source = stage / "src" / package.name
        shutil.copytree(package, source, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        constraints = stage / "constraints.txt"
        constraints.write_text("setuptools==84.2.1\n", encoding="ascii")
        subprocess.run([sys.executable, "-m", "build", "--wheel", "--dependency-constraints-txt", constraints],
                       cwd=stage, env={**os.environ, "SOURCE_DATE_EPOCH": "1704067200"}, check=True)
        wheel = stage / "dist" / output.name
        with zipfile.ZipFile(wheel) as archive:
            for file in source.rglob("*"):
                if file.is_file():
                    member = file.relative_to(source.parent).as_posix()
                    if archive.read(member) != file.read_bytes():
                        sys.exit(f"Wheel content mismatch: {member}")
        output.parent.mkdir(exist_ok=True)
        shutil.copyfile(wheel, output)
    print(f"sha256:{hashlib.sha256(output.read_bytes()).hexdigest()}  {output}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/build_release.py vX.Y.Z")
    build(sys.argv[1])
