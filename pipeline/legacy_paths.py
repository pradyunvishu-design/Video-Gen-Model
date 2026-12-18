"""Local discovery for optional legacy entry points; no dotenv loads, installs or network."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MAC_APPS = Path("/Applications")


def configured(name: str, default: Path) -> Path:
    """Relative overrides always belong to this checkout, not the caller's cwd."""
    value = os.environ.get(name, "").strip()
    return ROOT / Path(value).expanduser() if value else default


def asset(name: str, relative: str) -> Path:
    # Optional until the particular historical recipe actually needs the input.
    return configured(name, ROOT / "local-inputs" / relative)


def _required(path: Path, name: str, *, executable=False) -> Path:
    if not path.is_file() or (executable and not os.access(path, os.X_OK)):
        raise RuntimeError(f"{name} must point to an existing local "
                           + ("executable." if executable else "file."))
    return path


def worker_env() -> Path:
    path = configured("VIDEO_WORKER_ENV", ROOT / ".env.worker")
    if os.environ.get("VIDEO_WORKER_ENV", "").strip():
        _required(path, "VIDEO_WORKER_ENV")
    return path


def tool(command: str) -> Path:
    if command not in ("ffmpeg", "ffprobe"):
        raise ValueError("Unknown media tool.")
    key = "VIDEO_" + command.upper()
    local = ROOT / "tools/ffmpeg/bin" / (command + (".exe" if sys.platform == "win32" else ""))
    if os.environ.get(key, "").strip() or local.is_file():
        return _required(configured(key, local), key, executable=True)
    match = shutil.which(command)
    if match:
        return _required(Path(match), key, executable=True)
    raise RuntimeError(f"{command} unavailable. Set {key} or put the tool on PATH.")


def remotion(directory: Path) -> Path:
    binary = "remotion.cmd" if sys.platform == "win32" else "remotion"
    return _required(configured("VIDEO_REMOTION", directory / "node_modules/.bin" / binary),
                     "Remotion CLI (VIDEO_REMOTION)", executable=True)


def browser(*, chrome_only=False) -> Path:
    """Honor explicit overrides; do not let the CLI download a browser if discovery fails."""
    if os.environ.get("VIDEO_BROWSER", "").strip():
        return _required(configured("VIDEO_BROWSER", ROOT), "VIDEO_BROWSER", executable=True)
    names = ("chrome", "google-chrome", "google-chrome-stable")
    if not chrome_only:
        names += ("chromium", "chromium-browser", "msedge")
    candidates = [Path(match) for name in names if (match := shutil.which(name))]
    if sys.platform == "win32":
        for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            folder = os.getenv(var) or os.getenv(var.upper())
            if folder:
                candidates.append(Path(folder) / "Google/Chrome/Application/chrome.exe")
                if not chrome_only:
                    candidates.append(Path(folder) / "Microsoft/Edge/Application/msedge.exe")
    elif sys.platform == "darwin":
        candidates.append(MAC_APPS / "Google Chrome.app/Contents/MacOS/Google Chrome")
        if not chrome_only:
            candidates += [MAC_APPS / f"{app}.app/Contents/MacOS/{app}"
                           for app in ("Chromium", "Microsoft Edge")]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    raise RuntimeError("No compatible local browser found. Set VIDEO_BROWSER.")


def font_path(preferred: str) -> Path:
    """Preserve the requested face when present, otherwise match weight and font class."""
    if not preferred or Path(preferred).name != preferred or "\\" in preferred:
        raise ValueError("Expected a font filename.")
    name = Path(preferred).stem.lower()
    bold = name in {"arialbd", "arialbi", "arialblk", "ariblk", "impact", "georgiaz", "timesbi",
                    "georgiab", "consolab", "segoeuib", "seguisb", "bahnschrift"} or "bold" in name
    key = "VIDEO_FONT_BOLD" if bold else "VIDEO_FONT_REGULAR"
    if os.getenv(key, "").strip():
        return _required(configured(key, ROOT), key)
    if os.getenv("VIDEO_FONT_DIR", "").strip():
        return _required(configured("VIDEO_FONT_DIR", ROOT) / preferred, "VIDEO_FONT_DIR")
    mono = name.startswith("consol")
    serif = name.startswith(("georgia", "times"))
    face = "Courier New" if mono else ("Georgia" if serif else "Arial")
    family = "Mono" if mono else ("Serif" if serif else "Sans")
    weight = "Bold" if bold else "Regular"
    candidates = []
    if sys.platform == "win32":
        system = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates += [system / preferred, system / ("arialbd.ttf" if bold else "arial.ttf")]
    elif sys.platform == "darwin":
        folder = Path("/System/Library/Fonts/Supplemental")
        candidates += [folder / preferred, folder / (face + (" Bold" if bold else "") + ".ttf"),
                       folder / ("Arial Bold.ttf" if bold else "Arial.ttf")]
    else:
        base = Path("/usr/share/fonts/truetype")
        suffix = "SansMono" if mono else family
        candidates += [base / "dejavu" / ("DejaVu" + suffix + ("-Bold" if bold else "") + ".ttf")]
        candidates += [base / item / f"Liberation{family}-{weight}.ttf"
                       for item in ("liberation2", "liberation")]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError(f"No suitable local font. Set {key} to a local font file.")


def drawtext_font(preferred: str) -> str:
    path = font_path(preferred).as_posix()
    if any(c in path for c in "'\r\n"):
        raise RuntimeError("Use a drawtext font path without quotes or newlines.")
    return path.replace(":", r"\:")


def thumbnail_validator() -> Path:
    key = "VIDEO_THUMBNAIL_VALIDATOR"
    if os.getenv(key, "").strip():
        return _required(configured(key, ROOT), key)
    raise RuntimeError(f"Set {key} to a trusted local Python validator. Validation is required.")


def validate_thumbnail(image: str | Path, manifest: Path | None = None) -> dict:
    validator = thumbnail_validator()
    args = [sys.executable, str(validator), str(image)]
    if manifest is not None:
        args += ["--manifest", str(manifest), "--require-brand"]
    try:
        run = subprocess.run(args, capture_output=True, timeout=60, check=True)
        data = json.loads(run.stdout)
        if not isinstance(data, dict) or data.get("passed") is not True:
            raise ValueError
        if manifest is not None:
            checks = data.get("brand", {}).get("checks")
            if not isinstance(checks, dict) or not checks or not all(v is True for v in checks.values()):
                raise ValueError
        size = Path(image).stat().st_size
        if not 0 < size <= 2_000_000 or data.get("bytes", size) != size:
            raise ValueError
        return {**data, "bytes": size}
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("Thumbnail validation failed. Check validator, file and brand evidence.") from None
