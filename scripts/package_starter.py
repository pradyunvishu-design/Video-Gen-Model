"""Assemble a portable local starter, never a copy of the working folder."""
from __future__ import annotations

import argparse
import hashlib
import io
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "video-pipeline/"
# No recursive globs. Review any addition to this public surface explicitly.
FILES = (
    ".gitignore", "requirements-starter.txt", "docs/QUICKSTART.md",
    "examples/starter/brief.json", "examples/starter/scripted.json",
    "pipeline/__init__.py", "pipeline/models.py", "pipeline/script_profiles.py",
    "pipeline/motion_library.py", "pipeline/gemini_tts.py", "pipeline/project_store.py",
    "pipeline/composition_quality.py", "pipeline/starter/__init__.py", "pipeline/starter/__main__.py",
    "pipeline/starter/brief.py", "pipeline/starter/setup.py", "pipeline/starter/providers.py",
    "pipeline/starter/engine.py", "pipeline/starter/media.py", "pipeline/starter/visuals.py",
    "pipeline/animation_credits.py", "pipeline/starter/animations.py", "pipeline/starter/magic_hour.py",
    "tests/test_starter.py", "tests/test_starter_animation.py", "tests/test_animation_credits.py",
    "tests/test_starter_release.py", "scripts/package_starter.py", "scripts/verify_starter.py",
    "docs/ANIMATION.md", "pipeline/starter/credential_scope.py", "tests/test_starter_process.py",
)
README = """# Video Generation Pipeline

Unzip first. Open the extracted folder that contains requirements-starter.txt.
Start with [setup for Mac, Linux or Windows](docs/QUICKSTART.md). This is a
local pipeline, not a model or hosted service. Use Python 3.13 (minimum 3.12),
the four starter packages, FFmpeg and ffprobe. Before adding any keys, run:

```sh
python -m pipeline.starter doctor
python -m pipeline.starter demo
```

This technical verification demo produces 18.9 seconds of simple graphics
and tones, not speech or a production showcase. Open the printed preview.mp4.
No keys needed. Supply your own notes, script or footage: this standalone
starter does not research topics, retrieve clips, run the worker or publish.
To make your own draft, [choose your inputs](docs/QUICKSTART.md#3-choose-your-inputs).
[Optional animation](docs/ANIMATION.md) is off by default.
Use *init* to create a private environment file before
opting into any external provider. Source code only; no completed episodes,
recordings, third-party clips, production keys or account data are bundled.
"""
# Defense in depth, not a substitute for review. Do not read any real .env files.
SENSITIVE = re.compile(
    r"(?:sk-(?:or-v1-|proj-)|mhk_(?:live_|test_)?|gh[pousr]_|github_pat_|AIza)[A-Za-z0-9_-]{20,}"
    r"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    r"|(?i:Bearer\s+[A-Za-z0-9._-]{24,}|[?&](?:X-Amz-Signature|X-Goog-Signature)=)"
    r"|(?m:^[A-Z0-9_]*(?:API_KEY|ACCESS_TOKEN|PASSWORD|SECRET)=[^ \r\n#]{6,})"
    r"|(?:[A-Za-z]:[\\/]+|/)Users[\\/][\w.-]+[\\/]|/home/[\w.-]+/"
)
TEMPLATE_NAMES = ("GEMINI_API_KEY", "GEMINI_TTS_MODEL", "GEMINI_TTS_VOICE", "OPENROUTER_API_KEY",
                  "STARTER_WRITER_MODEL", "STARTER_REVIEW_MODEL", "MAGIC_HOUR_API_KEY")


def _read(root: Path, name: str) -> str:
    path = root / name
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError(f"Expected a small, unlinked source file: {name}")
    text = path.read_text(encoding="utf-8")
    if SENSITIVE.search(text):
        raise ValueError(f"Potentially private content in {name}. Review it before packaging.")
    return text


def package(destination: Path, root: Path = ROOT) -> str:
    """Return a deterministic ZIP digest, refusing to overwrite an existing file."""
    if destination.suffix.lower() != ".zip":
        raise ValueError("Choose a new .zip path.")
    root = root.resolve(strict=True)
    contents = {name: _read(root, name) for name in FILES}
    # Generate a minimal blank template rather than copying a development environment.
    contents[".env.example"] = "".join(f"{name}=\n" for name in TEMPLATE_NAMES)
    contents["README.md"] = README
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as bundle:
        for name in sorted(contents):
            entry = zipfile.ZipInfo(PREFIX + name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, contents[name].encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    payload = data.getvalue()
    with destination.open("xb") as output:
        output.write(payload)
    return hashlib.sha256(payload).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New ZIP in an existing directory")
    args = parser.parse_args()
    print("Starter SHA-256:", package(args.destination))
