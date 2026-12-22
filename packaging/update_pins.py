"""Refresh the exact versions the release build uses.

    python packaging/update_pins.py            # everything below
    python packaging/update_pins.py python     # just the Python packages
    python packaging/update_pins.py windows    # just libmpv / ffmpeg for Windows (needs gh)
    python packaging/update_pins.py actions    # GitHub Actions (same major version)

What gets pinned, and where:
  packaging/requirements-build.txt   every Python package in the Mac and Windows apps,
                                     at one exact version, with its checksums (sha256).
                                     Made from packaging/requirements-build.in by uv.
  packaging/windows-libs.json        the exact libmpv and ffmpeg downloads for Windows,
                                     with their checksums.
  .github/workflows/*.yml            each action at one exact commit ("@<sha> # v5.1.0").

requirements.txt, which people use to run the app from the code, keeps its
"this version or newer" ranges: this only pins what goes into the downloads.

Runs once a month on GitHub (.github/workflows/update-pins.yml), which opens a
pull request with whatever changed. GitHub's own token can't change workflow
files, so there it runs "actions --report", which only lists the updates;
apply them by running "python packaging/update_pins.py actions" on a computer
and pushing.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY_IN = ROOT / "packaging" / "requirements-build.in"
PY_LOCK = ROOT / "packaging" / "requirements-build.txt"
WIN_LOCK = ROOT / "packaging" / "windows-libs.json"
WORKFLOWS = ROOT / ".github" / "workflows"
PYTHON_VERSION = "3.12"           # the Python the release build uses (build.yml)

# The Windows helpers: where they come from, and how their files are named.
WINDOWS_LIBS = {
    "libmpv": {
        "repo": "shinchiro/mpv-winbuild-cmake",
        "tag": r"\d{8}",                                   # one release a day, by date
        "asset": r"mpv-dev-x86_64-\d{8}-git-[0-9a-f]+\.7z",
    },
    "ffmpeg": {
        "repo": "BtbN/FFmpeg-Builds",
        # The dated builds, not "latest": "latest" is rebuilt every day under the
        # same file name, so its checksum would never hold.
        "tag": r"autobuild-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}",
        "asset": r"ffmpeg-n\d+(\.\d+)*-\d+-g[0-9a-f]+-win64-gpl-shared-\d+(\.\d+)*\.zip",
    },
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ------------------------------------------------------------------ Python

def update_python() -> None:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is needed: python -m pip install uv")
    subprocess.run([uv, "pip", "compile", "--quiet", "--upgrade", "--universal",
                    "--python-version", PYTHON_VERSION, "--generate-hashes",
                    "--custom-compile-command", "python packaging/update_pins.py python",
                    str(PY_IN.relative_to(ROOT)), "-o", str(PY_LOCK.relative_to(ROOT))],
                   check=True, cwd=ROOT)
    print(f"Python packages: {PY_LOCK.relative_to(ROOT)} updated")


# ------------------------------------------------------------------ Windows libraries

def _newest(repo: str, tag_re: str, asset_re: str) -> tuple[str, str]:
    """The newest release of repo whose tag and one asset match: (tag, asset)."""
    out = subprocess.check_output(["gh", "api", f"repos/{repo}/releases?per_page=30"])
    for rel in json.loads(out):                       # newest first
        if rel.get("draft") or not re.fullmatch(tag_re, rel["tag_name"]):
            continue
        hits = sorted(a["name"] for a in rel["assets"] if re.fullmatch(asset_re, a["name"]))
        if hits:
            return rel["tag_name"], hits[-1]
    raise SystemExit(f"no release of {repo} has a file matching {asset_re}")


def update_windows() -> None:
    old = json.loads(WIN_LOCK.read_text()) if WIN_LOCK.exists() else {}
    new = {}
    tmp = Path(tempfile.mkdtemp())
    for key, src in WINDOWS_LIBS.items():
        tag, asset = _newest(src["repo"], src["tag"], src["asset"])
        if old.get(key, {}).get("tag") == tag and old[key].get("asset") == asset:
            new[key] = old[key]
            print(f"{key}: still {tag}")
            continue
        subprocess.run(["gh", "release", "download", tag, "-R", src["repo"], "-p", asset,
                        "-D", str(tmp), "--clobber"], check=True)
        new[key] = {"repo": src["repo"], "tag": tag, "asset": asset,
                    "sha256": sha256(tmp / asset)}
        print(f"{key}: {tag} {asset}")
    shutil.rmtree(tmp, ignore_errors=True)
    WIN_LOCK.write_text(json.dumps(new, indent=2) + "\n")


# ------------------------------------------------------------------ GitHub Actions

USES = re.compile(r"(uses:\s*)([\w.-]+/[\w.-]+)@([0-9a-f]{40}|v[\w.]+)(\s*#\s*(v[\w.]+))?")


def _tags(repo: str) -> dict[str, str]:
    """version tag -> the commit it points at (annotated tags peeled)."""
    out = subprocess.check_output(["git", "ls-remote", "--tags",
                                   f"https://github.com/{repo}"], text=True)
    tags: dict[str, str] = {}
    for line in out.splitlines():
        sha, ref = line.split("\t")
        name = ref.removeprefix("refs/tags/")
        peeled = name.endswith("^{}")
        name = name.removesuffix("^{}")
        if re.fullmatch(r"v\d+\.\d+\.\d+", name) and (peeled or name not in tags):
            tags[name] = sha
    return tags


def _key(tag: str) -> tuple:
    return tuple(int(x) for x in tag[1:].split("."))


def update_actions(write: bool) -> list[str]:
    """Move each action to the newest release of the major version it's on."""
    changes, cache = [], {}
    for wf in sorted(WORKFLOWS.glob("*.yml")):
        text = wf.read_text()

        def repl(m):
            repo, ref, shown = m.group(2), m.group(3), m.group(5) or m.group(3)
            major = re.match(r"v(\d+)", shown)
            if not major:
                return m.group(0)
            if repo not in cache:
                cache[repo] = _tags(repo)
            same = [t for t in cache[repo] if _key(t)[0] == int(major.group(1))]
            if not same:
                return m.group(0)
            best = max(same, key=_key)
            sha = cache[repo][best]
            if sha == ref and best == shown:
                return m.group(0)
            changes.append(f"{wf.name}: {repo} {shown} -> {best} ({sha[:12]})")
            return f"{m.group(1)}{repo}@{sha} # {best}"
        new = USES.sub(repl, text)
        if write and new != text:
            wf.write_text(new)
    for c in dict.fromkeys(changes):
        print(c)
    return changes


def main(argv: list[str]) -> int:
    report = "--report" in argv       # actions: list the updates, don't change the files
    what = {a for a in argv if not a.startswith("--")} or {"python", "windows", "actions"}
    if "python" in what:
        update_python()
    if "windows" in what:
        update_windows()
    if "actions" in what:
        update_actions(write=not report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
