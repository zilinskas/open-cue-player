"""Download libmpv and ffmpeg for the Windows build (run on GitHub Actions).

    python packaging/fetch_windows_libs.py build/bin

Uses the GitHub command-line tool (gh) that GitHub's machines have.
  libmpv-2.dll        from shinchiro/mpv-winbuild-cmake
  ffmpeg, ffprobe     from BtbN/FFmpeg-Builds (GPL, shared DLLs)

The exact downloads, and their checksums, are pinned in packaging/windows-libs.json
(refresh it with: python packaging/update_pins.py windows). A download whose
checksum doesn't match stops the build, so a changed file never reaches the app.
Without that file (or a pin for one library) the newest build is used, with a
warning, unless OPENCUE_REQUIRE_PINS=1, as on a release.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


LOCK = Path(__file__).resolve().parent / "windows-libs.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pinned(pin: dict, into: Path) -> Path:
    """Download exactly the pinned file and check its checksum."""
    print(f"{pin['repo']} {pin['tag']}: {pin['asset']} (pinned)", flush=True)
    r = subprocess.run(["gh", "release", "download", pin["tag"], "-R", pin["repo"],
                        "-p", pin["asset"], "-D", str(into), "--clobber"])
    f = into / pin["asset"]
    if r.returncode != 0 or not f.exists():
        raise SystemExit(f"The pinned {pin['asset']} is no longer on {pin['repo']} (old builds "
                         "get deleted). Run the \"Update pinned build parts\" workflow "
                         "(Actions tab) and merge its pull request.")
    got = _sha256(f)
    if got != pin["sha256"]:
        raise SystemExit(f"Checksum mismatch for {pin['asset']}: expected {pin['sha256']}, "
                         f"got {got}. The file changed since it was pinned; not using it.")
    return f


def get(key: str, repo: str, pattern: str, tag: str | None, into: Path) -> Path:
    pins = json.loads(LOCK.read_text()) if LOCK.exists() else {}
    if key in pins:
        return pinned(pins[key], into)
    if os.environ.get("OPENCUE_REQUIRE_PINS") == "1":
        raise SystemExit(f"No pin for {key} in {LOCK.name}: run the \"Update pinned build "
                         "parts\" workflow (Actions tab) and merge its pull request.")
    print(f"WARNING: {key} is not pinned ({LOCK.name}); using the newest build.", flush=True)
    return download(repo, pattern, tag, into)


def download(repo: str, pattern: str, tag: str | None, into: Path) -> Path:
    cmd = ["gh", "release", "view"] + ([tag] if tag else []) + ["-R", repo, "--json", "tagName,assets"]
    info = json.loads(subprocess.check_output(cmd))
    names = [a["name"] for a in info["assets"]]
    hits = sorted(n for n in names if re.fullmatch(pattern, n))
    if not hits:
        print("\n".join(names))
        raise SystemExit(f"no file matching {pattern} in {repo} {info['tagName']}")
    name = hits[-1]
    print(f"{repo} {info['tagName']}: {name}", flush=True)
    subprocess.run(["gh", "release", "download", info["tagName"], "-R", repo,
                    "-p", name, "-D", str(into), "--clobber"], check=True)
    return into / name


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp())

    mpv7z = get("libmpv", "shinchiro/mpv-winbuild-cmake", r"mpv-dev-x86_64-\d{8}-git-[0-9a-f]+\.7z", None, tmp)
    subprocess.run(["7z", "e", str(mpv7z), "libmpv-2.dll", f"-o{out}", "-y"], check=True)

    ffzip = get("ffmpeg", "BtbN/FFmpeg-Builds",
                     r"ffmpeg-n\d+(\.\d+)*-latest-win64-gpl-shared-\d+(\.\d+)*\.zip", "latest", tmp)
    with zipfile.ZipFile(ffzip) as z:
        for m in z.namelist():
            parts = m.split("/")
            if len(parts) == 3 and parts[1] == "bin" and parts[2].lower().endswith((".exe", ".dll")) \
                    and parts[2].lower() != "ffplay.exe":
                with z.open(m) as src, open(out / parts[2], "wb") as dst:
                    shutil.copyfileobj(src, dst)

    files = sorted(p.name for p in out.iterdir())
    print("helpers:", ", ".join(files))
    for need in ("libmpv-2.dll", "ffmpeg.exe", "ffprobe.exe"):
        if need not in files:
            raise SystemExit(f"{need} is missing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
