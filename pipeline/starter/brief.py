"""Versioned input. Notes, not provider output, own the order, evidence and media."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator, model_validator,
)

from ..motion_library import MotionItem, MotionSpec, Theme
from ..script_profiles import PLAYBOOKS
from .setup import Problem


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


# Prevent a credential pasted into a brief from reaching prompts, logs or video.
CREDENTIAL = re.compile(
    r"(?:mhk_(?:live_|test_)?[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|sk-(?:or-v1-|proj-)?[A-Za-z0-9_-]{20,}|"
    r"(?i:bearer\s+\S{12,}|(?:api[_ -]?key|access[_ -]?token)\s*[:=]\s*\S{8,}))"
)
PUNCTUATION = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "…": "..."})


Label = Annotated[str, StringConstraints(min_length=1, max_length=26)]


class Scene(Strict):
    headline: str = Field(min_length=3, max_length=48)
    layout: Literal["process", "comparison", "checklist"]
    labels: list[Label] = Field(min_length=2, max_length=3)
    narration: str = Field(min_length=12, max_length=420)

    @field_validator("headline", "labels", mode="before")
    @classmethod
    def plain_quotes(cls, value):
        def normalize(text):
            return text.translate(PUNCTUATION) if isinstance(text, str) else text
        return [normalize(text) for text in value] if isinstance(value, list) else normalize(value)

    @model_validator(mode="after")
    def readable(self):
        if CREDENTIAL.search(self.model_dump_json()):
            raise ValueError("credentials must not appear in a scene")
        if len(self.narration.split()) > 45:
            raise ValueError("split narration longer than 45 words")
        if len({label.casefold() for label in self.labels}) != len(self.labels):
            raise ValueError("duplicate labels")
        if any(not s.isprintable() or not s.isascii() for s in (self.headline, *self.labels)):
            raise ValueError("use single-line English display text without special characters")
        return self

    def motion(self, index: int, theme: Theme, attribution: str) -> MotionSpec:
        return MotionSpec(kind=self.layout, title=self.headline, theme=theme,
                          duration_seconds=20, items=[MotionItem(label=text) for text in self.labels],
                          source_label=attribution, evidence_ids=[f"claim_{index}"])


class Clip(Strict):
    filename: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,98}\.mp4$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rights: Literal["owned", "licensed", "public_domain"]
    attribution: str = Field(min_length=3, max_length=60, pattern=r"^[ -~]+$")
    start_seconds: float = Field(default=0, ge=0, le=3600)


class Animation(Strict):
    """One reviewed starting image, one short action. Never a fallback for missing footage."""
    profile: Literal["ltx_480p_test_v1"]
    seconds: int = Field(strict=True, ge=4, le=4)
    filename: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,98}\.(png|jpg|jpeg|webp)$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rights: Literal["owned", "licensed", "public_domain"]
    attribution: str = Field(min_length=3, max_length=60, pattern=r"^[ -~]+$")
    approved_for_upload: bool = Field(strict=True)
    action: str = Field(min_length=12, max_length=800, pattern=r"^[^\x00-\x1F]+$")
    purpose: str = Field(min_length=10, max_length=240)

    @model_validator(mode="after")
    def reviewed(self):
        if not self.approved_for_upload:
            raise ValueError("review the source image and authorize upload and animation first")
        return self


class Note(Strict):
    source_url: HttpUrl
    evidence: str = Field(min_length=20, max_length=1800)
    script: Scene | None = None
    clip: Clip | None = None
    animation: Animation | None = None

    @model_validator(mode="after")
    def one_source(self):
        if self.clip and self.animation:
            raise ValueError("supply an animation or a clip, not both")
        return self

    @field_validator("source_url")
    @classmethod
    def public_reference(cls, url: HttpUrl) -> HttpUrl:
        if url.scheme != "https" or url.username or url.password or url.query or url.fragment:
            raise ValueError("supply a public HTTPS citation without credentials, queries or fragments")
        return url


class Brief(Strict):
    version: Literal[1] = 1
    topic: str = Field(min_length=3, max_length=120)
    audience: str = Field(default="Curious beginners", min_length=3, max_length=180)
    format: str = "explainer"
    theme: Theme = "slate"
    notes: list[Note] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_mode(self):
        if CREDENTIAL.search(self.model_dump_json()):
            raise ValueError("remove any credentials from the brief")
        if self.format not in PLAYBOOKS:
            raise ValueError("unknown script playbook")
        if len({bool(note.script) for note in self.notes}) != 1:
            raise ValueError("provide scripts for all notes or none")
        for i, note in enumerate(self.notes, 1):
            if note.script:
                note.script.motion(i, self.theme, note.source_url.host)
        return self

    @property
    def animations(self) -> dict[int, Animation]:
        return {i: n.animation for i, n in enumerate(self.notes, 1) if n.animation}

    @property
    def needs_writer(self) -> bool:
        return self.notes[0].script is None

    @property
    def max_calls(self) -> int:
        return len(self.notes) + (2 if self.needs_writer else 0)


def read_brief(path: Path) -> Brief:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 150_000:
        raise Problem("Use a regular JSON brief of at most 150 KB.")
    return Brief.model_validate_json(path.read_bytes())
