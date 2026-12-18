"""Local preflight. No network, auto-installation, user profiles or worker imports."""
from __future__ import annotations

from dataclasses import dataclass, field
from importlib import import_module, metadata
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Mapping

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = {
    "Pillow": ("PIL.ImageFont", (10, 4), 14),
    "pydantic": ("pydantic", (2, 8), 3),
    "requests": ("requests", (2, 31), 3),
    "python-dotenv": ("dotenv", (1, 0), 2),
}
PROVIDERS = ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "MAGIC_HOUR_API_KEY")


class Problem(Exception):
    """Operator-safe message; do not pass input, subprocess or HTTP bodies here."""


def check_runtime(*, animation=False) -> list[str]:
    issues = []
    if sys.version_info < (3, 12):
        issues.append("Use Python 3.12 or newer.")
    for package, (module, minimum, maximum) in PACKAGES.items():
        try:
            version = tuple(int(s) for s in metadata.version(package).split(".")[:2])
            if not minimum <= version < (maximum,):
                raise ValueError
            import_module(module)
        except (ImportError, ValueError, OSError, metadata.PackageNotFoundError):
            issues.append(f"Check {package} in this interpreter (requirements-starter.txt).")
    for program, flags, needs in (
        ("ffmpeg", "-encoders", ("libx264", "aac")),
        ("ffmpeg", "-filters", ("scale", "fps", "loudnorm", "blackdetect", "freezedetect", "silencedetect", "volumedetect")
         + (("hqdn3d", "unsharp", "crop", "setsar", "format") if animation else ())),
        ("ffprobe", "-version", ("ffprobe",)),
    ):
        if not shutil.which(program):
            message = f"Put {program} on PATH and open a new shell."
            if message not in issues:
                issues.append(message)
            continue
        try:
            output = subprocess.check_output([program, "-hide_banner", flags], stderr=subprocess.STDOUT,
                                             timeout=10, text=True, errors="replace")
        except (OSError, subprocess.SubprocessError):
            issues.append(f"Check {program} {flags}; it did not run successfully.")
            continue
        # Inspect capability names, not a mention buried in another filter's description.
        available = ({row[1] for line in output.splitlines() if len(row := line.split()) >= 2}
                     if flags in ("-filters", "-encoders") else set(output.split()))
        missing = [item for item in needs if item not in available]
        if missing:
            issues.append(f"{program} needs: " + ", ".join(missing))
    return issues


def starter_env(root: Path = ROOT) -> Path:
    """Never use the worker's dotenv file as an implicit source of starter keys."""
    dedicated = root / ".env.starter"
    if (dedicated.exists() or dedicated.is_symlink() or (root / "pipeline/worker.py").exists()
            or (root / ".env.worker").exists() or (root / ".env.worker").is_symlink()):
        return dedicated
    return root / ".env"  # Standalone ZIPs, including existing installations.


def init_env(root: Path = ROOT) -> bool:
    """Create only; never merge, truncate, print or follow an existing credential file."""
    # Never copy legacy provider flags, worker config or a modified example with real secrets.
    sample = (
        "# Your own keys. Never commit this file. Omit OpenRouter for a scripted draft.\n"
        "GEMINI_API_KEY=\nOPENROUTER_API_KEY=\nMAGIC_HOUR_API_KEY=\n"
        f"GEMINI_TTS_MODEL={Settings.tts}\nGEMINI_TTS_VOICE={Settings.voice}\n"
        f"STARTER_WRITER_MODEL={Settings.writer}\nSTARTER_REVIEW_MODEL={Settings.reviewer}\n"
    )
    try:
        with open(starter_env(root), "x", encoding="utf-8",
                  opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(sample)
    except FileExistsError:
        return False
    return True


def local_settings(root: Path = ROOT) -> dict[str, str]:
    from dotenv import dotenv_values

    env = starter_env(root)
    if env.is_symlink() or (env.exists() and not env.is_file()):
        raise Problem(f"Expected a regular {env.name} file in the project root.")
    values = dotenv_values(env, interpolate=False) if env.exists() else {}
    names = (*PROVIDERS, "GEMINI_TTS_MODEL", "GEMINI_TTS_VOICE",
             "STARTER_WRITER_MODEL", "STARTER_REVIEW_MODEL")
    return {name: (os.environ.get(name, values.get(name)) or "").strip() for name in names}


# A local typo guard, not token authentication. Unknown opaque formats may
# legitimately work; the operator must check which service issued each one.
KNOWN_TOKEN = re.compile(r"(?<![a-zA-Z0-9])(?:mhk_|AIza|sk-|gh[pousr]_|github_pat_|xai-|gsk_|hf_|ya29\.)[a-zA-Z0-9_-]{8,}", re.I)


def key_family(value: str) -> str | None:
    token = value.lower()
    for prefix, field in (("aiza", PROVIDERS[0]), ("sk-or-", PROVIDERS[1]), ("mhk_", PROVIDERS[2])):
        if token.startswith(prefix):
            return field
    if token.startswith("sk-") or KNOWN_TOKEN.search(value):
        return "other"
    return None


def _is_key(value: str) -> bool:
    return (isinstance(value, str) and 16 <= len(value) <= 512 and value.isascii() and value.isprintable()
            and not re.search(r"\s|[<>]|\.\.\.|replace|example|paste[_-]|your[_-]|change[_-]?me|placeholder|redacted",
                              value, re.I))


@dataclass(frozen=True)
class Settings:
    gemini_key: str = field(default="", repr=False)
    openrouter_key: str = field(default="", repr=False)
    voice: str = "Achird"
    tts: str = "gemini-3.8-flash-tts"
    writer: str = "openai/gpt-4.1-mini"
    reviewer: str = "openai/gpt-4.1"
    magic_hour_key: str = field(default="", repr=False)

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> Settings:
        return cls(values.get("GEMINI_API_KEY", ""), values.get("OPENROUTER_API_KEY", ""),
                   values.get("GEMINI_TTS_VOICE") or cls.voice, values.get("GEMINI_TTS_MODEL") or cls.tts,
                   values.get("STARTER_WRITER_MODEL") or cls.writer,
                   values.get("STARTER_REVIEW_MODEL") or cls.reviewer, values.get("MAGIC_HOUR_API_KEY", ""))

    def validate_fields(self) -> None:
        keys = (self.gemini_key, self.openrouter_key, self.magic_hour_key)
        for name, value in zip(PROVIDERS, keys, strict=True):
            if value and (not _is_key(value) or key_family(value) not in (None, name)):
                raise Problem(f"Check {name}: use that provider's own key, or leave it blank if unused.")
        if len(set(self.secrets)) != len(self.secrets):
            raise Problem("Use distinct provider keys in the correct fields.")
        for option in (self.tts, self.voice, self.writer, self.reviewer):
            if KNOWN_TOKEN.search(option) or any(value in option for value in self.secrets):
                raise Problem("Do not put keys in model or voice settings.")

    def validate_animation(self) -> None:
        self.validate_fields()
        if not self.magic_hour_key:
            raise Problem("Provide a separate MAGIC_HOUR_API_KEY for the optional animation stage.")

    @property
    def secrets(self):
        return tuple(v for v in (self.gemini_key, self.openrouter_key, self.magic_hour_key) if v)

    def validate(self, writing: bool) -> None:
        names = [name for name, value in zip(PROVIDERS[:2], (self.gemini_key, self.openrouter_key), strict=True)
                 if (writing or name == "GEMINI_API_KEY") and not _is_key(value)]
        if names:
            raise Problem("Missing or placeholder key. Set in the starter configuration: " + ", ".join(names))
        self.validate_fields()
        if not re.fullmatch(r"gemini-[a-z0-9.-]+-tts(?:-preview)?", self.tts):
            raise Problem("Set GEMINI_TTS_MODEL to a supported Gemini speech model ID.")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,40}", self.voice):
            raise Problem("Use a single prebuilt narrator name in GEMINI_TTS_VOICE.")
        if writing:
            if not all(re.fullmatch(r"[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+", name)
                       for name in (self.writer, self.reviewer)) or self.writer.lower() == self.reviewer.lower():
                raise Problem("Set two distinct structured-output models in STARTER_WRITER_MODEL and STARTER_REVIEW_MODEL.")
