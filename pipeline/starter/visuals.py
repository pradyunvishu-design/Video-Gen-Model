"""Small, offline raster backend for the shared MotionSpec. No web fonts or JS."""
from __future__ import annotations

from functools import lru_cache
from math import pi, sin

from PIL import Image, ImageDraw, ImageFont

from ..motion_library import MotionSpec, THEMES
from .setup import Problem

SIZE = (1920, 1080)
FPS = 30


@lru_cache(maxsize=96)
def _font(size: int, display: bool = False):
    names = ("Georgia.ttf", "DejaVuSerif.ttf", "LiberationSerif-Regular.ttf") if display else (
        "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf")
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def _fit(text, width, size, minimum=32, display=False):
    for px in range(size, minimum - 1, -2):
        font = _font(px, display)
        if font.getlength(text) <= width:
            return font
    raise Problem("Shorten the headline, label or attribution to fit the 1080p frame.")


def _ease(value):
    return 1 - (1 - min(1, max(0, value))) ** 3


def _blend(a, b, t):
    return tuple(round(int(a[i:i+2], 16) * (1 - t) + int(b[i:i+2], 16) * t) for i in (1, 3, 5))


def frame(spec: MotionSpec, progress: float, *, tones=()) -> Image.Image:
    """Relationship first: paired examples, causal sequence or independent findings."""
    bg, ink, muted, accent, rule = THEMES[spec.theme]
    page = Image.new("RGB", SIZE, bg)
    draw = ImageDraw.Draw(page)
    head = _fit(spec.title, 1610, 96, 48, True)
    draw.text((150, 204), spec.title, fill=ink, font=head, anchor="lm")
    n = len(spec.items)
    title_y = 564
    if spec.kind == "process":
        step = 1610 / n
        font = min((_fit(item.label, step - 60, 60, 28) for item in spec.items), key=lambda f: f.size)
    else:
        font = min((_fit(item.label, 720 if tones else 1380, 80) for item in spec.items),
                   key=lambda f: f.size)
    for i, item in enumerate(spec.items):
        onset = i * 0.58 / (n - 1)
        t = _ease((progress - onset) / 0.11) if i and not tones else 1
        y = title_y + (i - (n - 1) / 2) * 165
        color = _blend(bg, ink, t)
        key = _blend(bg, accent, t)
        offset = int(14 * (1 - t))
        if spec.kind == "comparison":
            draw.text((156, y), chr(65 + i), fill=key, font=_font(38), anchor="lm")
            draw.text((274, y + offset), item.label, fill=color, font=font, anchor="lm")
            if tones:
                # Same horizontal time scale; higher frequency means more cycles.
                x = min(1, max(0, (progress - 0.1) / 0.72))
                draw.line((856, y, 1766, y), fill=rule, width=2)
                points = [(856 + j, y - 46 * sin(2 * pi * tones[i] * j / 66000))
                          for j in range(round(910 * x))]
                if len(points) > 1:
                    draw.line(points, fill=accent, width=5, joint="curve")
        elif spec.kind == "process":
            x = 160 + i * step
            draw.text((x, 470), f"{i + 1:02}", font=_font(36), fill=key, anchor="lm")
            draw.text((x, 638 + offset), item.label, font=font, fill=color, anchor="lm")
            if i < n - 1:
                extent = _ease((progress - onset) * (n - 1) / 0.58)
                tip = x + (step - 35) * extent
                draw.line((x, 534, tip, 534), fill=key, width=4)
                if extent > 0.06:
                    draw.line([(tip-15, 521), (tip, 534), (tip-15, 547)], fill=key, width=4)
        else:
            draw.text((304, y + offset), item.label, fill=color, font=font, anchor="lm")
            draw.line([(164, y), (181, y+17), (222, y-24)], fill=key, width=7, joint="curve")
    draw.line((150, 942, 216, 942), fill=accent, width=3)
    draw.text((244, 942), spec.source_label, font=_fit(spec.source_label, 1510, 30, 20),
              fill=muted, anchor="lm")
    return page
