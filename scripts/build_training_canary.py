"""Review existing 30-second canary artifacts, never generate, approve or publish by default."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from pipeline.composition_quality import sha as _sha256
from pipeline.training_loop import post_render_metrics
from pipeline.visual_qc import frame_near_black_ratio

OUTPUT = Path(__file__).resolve().parents[1] / "output" / "canary"
PROPS = OUTPUT / "canary.props.json"
VIDEO = OUTPUT / "canary.mp4"
PRE_RENDER = OUTPUT / "canary.pre-render-review.json"
STILL_REVIEW = OUTPUT / "canary.still-review.json"
FINAL_REVIEW = OUTPUT / "canary.final-review.json"
STILLS = {key: OUTPUT / f"{key}.png" for key in ("opening", "midpoint", "exit")}


def approve_stills(notes: str, reviewer: str, decision: str) -> dict:
    missing = [path.name for path in STILLS.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError("representative stills are missing: " + ", ".join(missing))
    metrics = {}
    for name, path in STILLS.items():
        with Image.open(path) as image:
            resolution = list(image.size)
        metrics[name] = {
            "path": path.name,
            "sha256": _sha256(path),
            "resolution": resolution,
            "near_black_ratio": round(frame_near_black_ratio(path), 4),
        }
    checks = {
        "resolution": all(item["resolution"] == [1920, 1080] for item in metrics.values()),
        "no_empty_frame": all(item["near_black_ratio"] < .80 for item in metrics.values()),
        "independent_human_approval": decision == "approve" and bool(reviewer.strip()) and bool(notes.strip()),
    }
    review = {
        "passed": all(checks.values()),
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "props_sha256": _sha256(PROPS),
        "checks": checks,
        "notes": notes.strip(),
        "reviewer": reviewer.strip(),
        "decision": decision,
        "stills": metrics,
    }
    STILL_REVIEW.write_text(json.dumps(review, indent=2), encoding="utf-8")
    if not review["passed"]:
        raise RuntimeError("Still approval requires a reviewer, notes and valid frames.")
    return review


def finalize() -> dict:
    required = [PROPS, PRE_RENDER, STILL_REVIEW, VIDEO]
    missing = [path.name for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("final training review is missing: " + ", ".join(missing))
    pre_render = json.loads(PRE_RENDER.read_text(encoding="utf-8"))
    still_review = json.loads(STILL_REVIEW.read_text(encoding="utf-8"))
    current_props_hash = _sha256(PROPS)
    if not pre_render.get("passed") or not still_review.get("passed"):
        raise RuntimeError("pre-render or representative-still gate did not pass")
    if pre_render.get("props_sha256") != current_props_hash or still_review.get("props_sha256") != current_props_hash:
        raise RuntimeError("pre-render or representative-still review is stale for the current props")
    reviewed_stills = still_review.get("stills")
    if not isinstance(reviewed_stills, dict) or set(reviewed_stills) != set(STILLS):
        raise RuntimeError("representative-still review does not bind the exact required still set")
    stale_stills = []
    for name, path in STILLS.items():
        record = reviewed_stills.get(name)
        expected_hash = record.get("sha256") if isinstance(record, dict) else None
        if (
            not isinstance(record, dict)
            or record.get("path") != path.name
            or not isinstance(expected_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None
            or not path.is_file()
            or _sha256(path) != expected_hash
        ):
            stale_stills.append(name)
    if stale_stills:
        raise RuntimeError(
            "representative-still review is stale for: " + ", ".join(stale_stills)
        )
    spec = json.loads(PROPS.read_text(encoding="utf-8"))
    metrics = post_render_metrics(
        VIDEO, spec, expected_duration=30.0,
    )
    checks = {
        "pre_render_lint": bool(pre_render["passed"]),
        "representative_stills": bool(still_review["passed"]),
        "post_render_metrics": bool(metrics["passed"]),
        "publishing_disabled": pre_render["publishing_enabled"] is False,
    }
    review = {
        "passed": all(checks.values()),
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
        "profile_version": spec.get("visualStyleProfileVersion"),
        "artifact_sha256": _sha256(VIDEO),
        "pre_render_review": PRE_RENDER.name,
        "representative_still_review": still_review,
        "post_render_metrics": metrics,
        "artifacts": {
            "video": VIDEO.name,
            "props": PROPS.name,
            "review": FINAL_REVIEW.name,
            "stills": {name: path.name for name, path in STILLS.items()},
        },
        "promotion": {
            "approved": False,
            "reason": "Awaiting separate human review; publication disabled.",
        },
    }
    FINAL_REVIEW.write_text(json.dumps(review, indent=2), encoding="utf-8")
    if not review["passed"]:
        raise RuntimeError("Post-render review failed.")
    return review
