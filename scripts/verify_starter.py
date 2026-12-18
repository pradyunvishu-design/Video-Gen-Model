"""Offline release check for a trusted, locally built starter ZIP (executes its code)."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import os
import stat
import subprocess
import sys
import tempfile
import zipfile

# Intentionally independent of the packager: additions AND removals require review.
EXPECTED = frozenset("""
.env.example .gitignore README.md requirements-starter.txt
docs/QUICKSTART.md docs/ANIMATION.md
examples/starter/brief.json examples/starter/scripted.json
pipeline/__init__.py pipeline/animation_credits.py pipeline/composition_quality.py
pipeline/gemini_tts.py pipeline/models.py pipeline/motion_library.py
pipeline/project_store.py pipeline/script_profiles.py
pipeline/starter/__init__.py pipeline/starter/__main__.py pipeline/starter/animations.py
pipeline/starter/brief.py pipeline/starter/engine.py pipeline/starter/magic_hour.py
pipeline/starter/media.py pipeline/starter/providers.py pipeline/starter/setup.py
pipeline/starter/visuals.py pipeline/starter/credential_scope.py
scripts/package_starter.py scripts/verify_starter.py
tests/test_starter.py tests/test_starter_release.py tests/test_starter_animation.py
tests/test_animation_credits.py tests/test_starter_process.py
""".split())
BLANK = {"GEMINI_API_KEY", "OPENROUTER_API_KEY", "MAGIC_HOUR_API_KEY", "GEMINI_TTS_MODEL",
         "GEMINI_TTS_VOICE", "STARTER_WRITER_MODEL", "STARTER_REVIEW_MODEL"}


def inventory(archive):
    files = archive.infolist()
    if (len(files) != len(EXPECTED)
            or {f.filename for f in files} != {"video-pipeline/" + p for p in EXPECTED}
            or any(f.file_size > 1_000_000 or not stat.S_ISREG(f.external_attr >> 16) for f in files)):
        raise ValueError("Unexpected, duplicated, linked or missing starter files")
    template = archive.read("video-pipeline/.env.example").decode("utf-8").splitlines()
    if len(template) != len(BLANK) or set(template) != {key + "=" for key in BLANK}:
        raise ValueError("Starter template must have exactly the reviewed empty settings")


_RUN = """
import importlib, os, sys
from pathlib import Path
root = Path.cwd().resolve()
sys.path.insert(0, str(root))
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("offline release check")
    if event == "subprocess.Popen":
        name = Path(str(args[0])).stem.lower()
        if name not in {"ffmpeg", "ffprobe"}:
            raise RuntimeError("unexpected child command")
sys.addaudithook(offline)
for path in sorted((root / "pipeline").rglob("*.py")):
    name = ".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__")
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve() == path, "import escaped extracted source"
from pipeline.starter.__main__ import main
from pipeline.project_store import load_project
from pipeline.composition_quality import sha
assert not (root / ".env").exists()
assert main(["doctor"]) == 0
for example in ("brief", "scripted"):
    assert main(["generate", "examples/starter/" + example + ".json"]) == 0
assert not (root / "output").exists()
assert main(["demo"]) == 0
folder, = (root / "output/starter").glob("demo-*")
movie = folder / "preview.mp4"
stamp = movie.stat().st_mtime_ns
assert main(["demo"]) == 0 and movie.stat().st_mtime_ns == stamp
episode = load_project(folder)
assert episode.qc["technical"]["technical_passed"]
assert episode.episode["publishing_enabled"] is False
assert not episode.episode["provider_requests"] and not episode.narration["human_listening_approved"]
assert sha(movie) == episode.episode["output_hashes"]["preview.mp4"]
assert main(["init"]) == 0
assert main(["check", "examples/starter/scripted.json"]) == 1
print("ISOLATED_STARTER_OK", sha(movie))
"""


def verify(path: Path):
    # Not a sandbox for arbitrary code. Verify only a trusted build; never inherit
    # credentials or PYTHONPATH, and isolate imports from the source checkout.
    with tempfile.TemporaryDirectory(prefix="starter release check ") as workspace:
        with zipfile.ZipFile(path) as archive:
            inventory(archive)
            archive.extractall(workspace)
        folder = Path(workspace) / "video-pipeline"
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
        env.update({"TMPDIR": workspace, "TEMP": workspace, "TMP": workspace, "LC_ALL": "C"})
        try:
            result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", _RUN],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=360,
                                    env=env, cwd=folder, text=True, errors="replace")
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Could not complete isolated offline verification") from None
        if result.returncode or "ISOLATED_STARTER_OK" not in result.stdout or "Reused:" not in result.stdout:
            raise ValueError("Extracted starter failed imports, offline commands, rendering or cache checks")
        return result.stdout.split("ISOLATED_STARTER_OK ")[-1].strip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    package = parser.parse_args().archive
    print("Verified offline demo SHA-256:", verify(package))
    print("Starter SHA-256:", hashlib.sha256(package.read_bytes()).hexdigest())
