"""In-process entry points for a trusted local operator, independent of the CLI."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import tempfile
from datetime import date
from pathlib import Path

from ..animation_credits import root_lock
from ..composition_quality import sha
from ..models import Claim, EpisodeProject, Script, ScriptBeat, Shot, Source
from ..project_store import canonical_hash, mark_stage, save_project, stage_is_current
from ..script_profiles import ScriptProfile
from .animations import Jobs, authorize, check_seeds, identity
from .brief import Brief, read_brief
from .media import assemble, check_clips, timeline
from .providers import Calls
from .setup import ROOT, Problem, Settings, check_runtime
from .visuals import FPS, frame

VERSION = "starter-v1.1"
ARTIFACTS = {"video": "preview.mp4", "poster_frame": "poster.png", "audio": "soundtrack.wav"}


@dataclass(frozen=True)
class Result:
    folder: Path
    calls_sent: int
    reused_video: bool
    animation_submissions: int = 0
    new_animation_credits: int = 0
    reused_animation_credits: int = 0

    @property
    def video(self) -> Path:
        return self.folder / "preview.mp4"


def _cover_text(headline, topic):
    for option in (headline, topic):
        if 3 <= len(option.split()) <= 5:
            return option
    return " ".join(topic.split()[:5]) if len(topic.split()) > 5 else f"Understanding {topic} better"


def _project(brief, scenes, rows, run_id, calls, settings):
    demo = run_id.startswith("demo-")
    beats, sources, claims, rights, shots, timings = [], [], [], [], [], []
    position = 0
    for i, (note, scene, (motion, count)) in enumerate(zip(brief.notes, scenes, rows, strict=True), 1):
        sid, cid, bid = f"source_{i}", f"claim_{i}", f"beat_{i}"
        sources.append(Source(id=sid, title=note.source_url.host, url=note.source_url, text=note.evidence))
        claims.append(Claim(id=cid, text=note.evidence, source_ids=[sid]))
        beats.append(ScriptBeat(id=bid, claim_ids=[cid], source_ids=[sid], narration=scene.narration,
                                purpose="hook" if i == 1 else "evidence", visual_direction=scene.headline))
        credit = (note.clip.model_dump() if note.clip else
                  {"rights": "original_graphic", "attribution": motion.source_label})
        rights.append({"shot_id": f"shot_{i}", "source_id": sid, **credit})
        shots.append(Shot(id=f"shot_{i}", beat_id=bid, source_id=sid, start_seconds=position / FPS,
                          duration_seconds=count / FPS, motion_style="locked",
                          source_in_seconds=note.clip.start_seconds if note.clip else 0,
                          asset_type="provided_clip" if note.clip else "motion_graphic",
                          asset_path=note.clip.filename if note.clip else "",
                          rights_note=credit["rights"]))
        timings.append({"beat_id": bid, "start_frame": position, "end_frame_exclusive": position + count,
                        "motion": None if note.clip else motion.model_dump(mode="json")})
        position += count
    return EpisodeProject(
        episode_id=f"starter_{run_id}", scheduled_date=date.today().isoformat(), status="human_review_required",
        episode={"publishing_enabled": False, "starter_version": VERSION, "fixture": demo,
                 "script_origin": "openrouter" if brief.needs_writer else "supplied",
                 "provider_requests": calls.receipts, "fact_review": "independent_model_pass" if brief.needs_writer
                 else "not_automated"},
        sources=sources, claims=claims, shots=shots, rights=rights,
        script_profile=ScriptProfile(niche="general", subject=brief.topic, audience=brief.audience,
                                     viewer_payoff=scenes[-1].headline, format=brief.format),
        script=Script(title=brief.topic, description=brief.topic, tags=[], beats=beats,
                      thumbnail_text=_cover_text(scenes[0].headline, brief.topic),
                      disclosure="Offline example with test tones." if demo else (
                          "AI narration. For review only." if settings else "Supplied audio. For review only.")),
        narration={"kind": "test_tones" if demo else ("gemini" if settings else "supplied_audio"),
                   "voice": settings.voice if settings else None, "model": settings.tts if settings else None,
                   "human_listening_approved": False},
        timeline={"fps": FPS, "frames": position, "beats": timings},
    )


def demo(output: Path) -> Result:
    """Isolated test: no .env reader, API keys, live mode or external inputs."""
    example = read_brief(ROOT / "examples/starter/scripted.json")
    if example.needs_writer or example.animations or any(note.clip for note in example.notes):
        raise Problem("Restore the original offline demo JSON.")
    return _run(example, output, ROOT, None, 0)


def _takes(brief, voice_dir):
    if brief.needs_writer:
        raise Problem("Local audio needs a fully scripted brief. See scripted.json.")
    takes = [voice_dir / f"{i:02}.wav" for i in range(1, len(brief.notes) + 1)]
    for take in takes:
        if take.is_symlink() or not take.is_file() or take.stat().st_size > 1_100_000:
            raise Problem(f"Provide {take.name} in the voice directory: 24 kHz mono PCM16 WAV, max 19.7 s.")
    return takes


def render_local(brief: Brief, *, media_dir: Path, output: Path, voice_dir: Path) -> Result:
    """Purely offline. Even an animated brief cannot opt this entry point into spending."""
    authorize(brief, None, 0)
    return _run(brief, output, media_dir, None, 0, supplied=_takes(brief, voice_dir))


def generate(brief: Brief, *, media_dir: Path, output: Path, settings: Settings,
             allow_paid_calls: int = 0, allow_animation_credits: int = 0,
             voice_dir: Path | None = None) -> Result:
    """Explicit provider allowances: speech/writing calls and animation credits are disjoint."""
    authorize(brief, settings, allow_animation_credits)
    supplied = _takes(brief, voice_dir) if voice_dir is not None else None
    needed = 0 if supplied else brief.max_calls
    if type(allow_paid_calls) is not int or allow_paid_calls < needed:
        raise Problem(f"Authorize up to {needed} requests for this brief; no calls made.")
    if not supplied:
        settings.validate(brief.needs_writer)
    if any(key in brief.model_dump_json() for key in settings.secrets):
        raise Problem("Remove provider credentials from your brief before continuing.")
    animation = None
    if brief.animations:
        check_seeds(brief, media_dir)
        animation = (settings, allow_animation_credits, media_dir)
    return _run(brief, output, media_dir, None if supplied else settings, needed, supplied, animation)


def _illustrations(project, brief, receipts, submitted):
    project.script.disclosure += " Includes synthetic illustrations upscaled from 480p; not source footage."
    project.episode["animation_requests"] = {}
    for i, record in receipts.items():
        spec = brief.notes[i-1].animation
        shot = project.shots[i-1]
        shot.asset_type = "concept_animation"
        shot.asset_path = f"../animation-receipts/{record['request']}.mp4"
        shot.asset_fingerprint = record["sha256"]
        shot.semantic_target = spec.purpose
        shot.rights_note = "Seed: " + spec.rights + ". Check generated-output rights separately."
        project.rights[i-1] = {"source_id": shot.source_id, "shot_id": shot.id,
                               "rights": "generated_output_review_required", "seed_rights": spec.rights,
                               "seed_sha256": spec.sha256, "attribution": spec.attribution,
                               "request": record["request"], "sha256": record["sha256"]}
        project.timeline["beats"][i-1]["motion"] = None
        request = record["request"]
        project.episode["animation_requests"][request] = dict(record, submitted_this_build=request in submitted)
    # Repeated notes share one request. Preserve the historical cost of
    # these assets separately from what this successful build submitted.
    project.costs.update(_costs(project.episode["animation_requests"]))


def _costs(records):
    total = sum(r["credits_charged"] for r in records.values())
    new = sum(r["credits_charged"] for r in records.values() if r["submitted_this_build"])
    return {"magic_hour_credits": total, "magic_hour_new_credits": new,
            "magic_hour_reused_credits": total - new}


def _manifest_hash(document):
    # Hash the complete JSON object, not just its input fingerprint and media.
    # Exclude only the digest itself. This detects corruption, not forgery.
    fields = dict(document["episode"])
    fields.pop("manifest_sha256", None)
    return canonical_hash(["starter-manifest-v1", dict(document, episode=fields)])


def _verified_manifest(directory):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    try:
        data = json.loads((directory / "episode_project.json").read_bytes(), object_pairs_hook=unique)
        if data["episode"].get("manifest_sha256") != _manifest_hash(data):
            raise ValueError
        return EpisodeProject.model_validate(data)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        raise Problem("Project manifest integrity or accounting cannot be verified. Restore the original "
                      "draft and checkpoints; legacy manifests need review. No automatic rebuild.") from None


def _complete(saved, folder, inputs, *, pending=None):
    def ready(name, digest):
        path = folder / name
        if pending and (pending / name).exists():
            path = pending / name
        return path.is_file() and not path.is_symlink() and sha(path) == digest

    if "animation" in inputs:
        records = saved.episode.get("animation_requests", {})
        if set(records) != set(inputs["animation"].values()) or saved.costs != _costs(records):
            raise Problem("Animation accounting changed. Verify the private draft and ledger before resuming.")
    hashes = saved.episode.get("output_hashes")
    report = saved.qc.get("technical", {})
    return (stage_is_current(saved, "starter", inputs)
            and saved.episode.get("publishing_enabled") is False
            and saved.status == "human_review_required"
            and saved.artifacts == ARTIFACTS and isinstance(hashes, dict)
            and set(hashes) == set(ARTIFACTS.values())
            and report.get("technical_passed") is True
            and report.get("video_sha256") == hashes["preview.mp4"]
            and report.get("report_hash") == canonical_hash({k: v for k, v in report.items() if k != "report_hash"})
            and all(ready(name, digest) for name, digest in hashes.items()))


def _promote(folder, inputs, stage=None):
    """Recover a checked set under the output lock. Only the manifest commits the set."""
    pending = folder / ".promoting"
    names = (*ARTIFACTS.values(), "episode_project.json")
    try:
        if stage is not None:
            stage.replace(pending)
        if not pending.is_dir() or pending.is_symlink():
            raise ValueError
        remaining = set()
        for path in pending.iterdir():
            if path.name not in names or path.is_symlink() or not path.is_file():
                raise ValueError
            remaining.add(path.name)
        if remaining and "episode_project.json" not in remaining:
            raise ValueError
        saved = _verified_manifest(pending if remaining else folder)
        if not _complete(saved, folder, inputs, pending=pending):
            raise ValueError
        for name in names:
            if name in remaining:
                (pending / name).replace(folder / name)
        pending.rmdir()
        return saved
    except OSError:
        raise Problem("Output promotion interrupted. Check disk space and permissions; rerun the same command.") from None
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Problem("Incomplete or changed output promotion. Restore the private draft and .promoting folder.") from None


@contextmanager
def locked_output(output):
    """Non-blocking single-writer lease for render, provider calls and checkpoints."""
    root = Path(output)
    if root.is_symlink():
        raise Problem("Use a private, non-linked output directory.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with root_lock(root) as locked:
            yield locked
    except RuntimeError as error:
        if "root is busy" not in str(error):
            raise
        raise Problem("This output directory is busy. Retry when the current run finishes.") from None


def _run(brief, output, media_dir, settings, max_calls, supplied=None, animation=None):
    with locked_output(output) as root, tempfile.TemporaryDirectory(prefix=".inputs-", dir=root) as scratch:
        clips = check_clips(brief, media_dir, snapshots=Path(scratch))
        return _render_locked(brief, root, clips, settings, max_calls, supplied, animation)


def _render_locked(brief, root, clips, settings, max_calls, supplied, animation):
    issues = check_runtime(animation=bool(animation))
    if issues:
        raise Problem(" ".join(issues))
    fixture = settings is None and supplied is None
    public_config = None if settings is None else {
        "tts": settings.tts, "voice": settings.voice,
        "writing": [settings.writer, settings.reviewer] if brief.needs_writer else None}
    material = brief.model_dump(mode="json")
    for note in material["notes"]:
        if note["animation"] is None:
            del note["animation"]  # Preserve the cache identities of pre-animation drafts.
    inputs = {"version": VERSION, "brief": material, "config": public_config}
    if clips:
        inputs["approved_clip_snapshot"] = 1  # Do not reuse pre-snapshot output as verified.
    jobs = None
    if animation:
        credentials, ceiling, media_dir = animation
        jobs = Jobs(root, credentials, create=True)
        jobs.plan(brief.animations, ceiling)
        inputs["animation_accounting"] = 1
        inputs["animation"] = {str(i): identity(a) for i, a in brief.animations.items()}
    if supplied:
        inputs["audio"] = [sha(path) for path in supplied]
    prefix = "demo-" if fixture else ("local-" if supplied else "draft-")
    run_id = prefix + canonical_hash(inputs)[:20]
    folder = root / run_id
    cache = root / "checkpoints"
    for directory in (root, folder, cache):
        if directory.is_symlink():
            raise Problem("Use a private, non-linked output directory.")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(path.is_symlink() for directory in (folder, cache) for path in directory.iterdir()):
        raise Problem("Remove links from this output folder before continuing.")
    if (folder / "episode_project.json").exists():
        try:
            saved = _verified_manifest(folder)
            if not (folder / ".promoting").exists() and _complete(saved, folder, inputs):
                return Result(folder, 0, True, reused_animation_credits=saved.costs["magic_hour_credits"])
        except (ValueError, TypeError, AttributeError, KeyError):
            raise Problem("Invalid project manifest. Inspect this output directory before resuming.") from None
        if not stage_is_current(saved, "starter", inputs) or saved.status != "human_review_required":
            raise Problem("A different or reviewed project occupies this directory. Choose a new output root.")
    if (folder / ".promoting").exists():
        saved = _promote(folder, inputs)
        return Result(folder, 0, True, reused_animation_credits=saved.costs["magic_hour_credits"])
    calls = Calls(cache, max_calls, repair_only=(folder / "episode_project.json").exists())
    scenes = [n.script for n in brief.notes] if settings is None else calls.script(brief, settings)
    for i, (note, scene) in enumerate(zip(brief.notes, scenes, strict=True), 1):
        if not note.clip and not note.animation:
            frame(scene.motion(i, brief.theme, note.source_url.host), 1)
    # Deliberately lazy: reject an unusable take/short clip before spending on the next line.
    takes = supplied or (None if fixture else calls.speech(scene.narration, settings) for scene in scenes)
    rows, pcm = timeline(brief, scenes, takes, clips)
    project = _project(brief, scenes, rows, run_id, calls, settings)
    if supplied:
        if inputs["audio"] != [sha(path) for path in supplied]:
            raise Problem("Supplied audio changed while reading. Retry with stable files.")
        project.narration["take_sha256"] = inputs["audio"]
    if jobs:
        receipts = jobs.finish(brief.animations, media_dir, ceiling, clips)
        _illustrations(project, brief, receipts, jobs.submitted)
    # A failed encoder never touches a previously reviewed file. Stage on
    # the destination filesystem and replace the commit marker (manifest) last.
    with tempfile.TemporaryDirectory(prefix=".render-", dir=root) as scratch:
        stage = Path(scratch)
        report = assemble(brief, clips, rows, pcm, stage, demo=fixture)
        project.qc["technical"] = report
        project.artifacts = dict(ARTIFACTS)
        project.episode["output_hashes"] = {name: sha(stage / name) for name in ARTIFACTS.values()}
        mark_stage(project, "starter", inputs)
        project.episode["manifest_sha256"] = _manifest_hash(project.model_dump(mode="json"))
        save_project(project, stage)
        _promote(folder, inputs, stage)
    return Result(folder, calls.sent, False, len(jobs.submitted) if jobs else 0,
                  project.costs.get("magic_hour_new_credits", 0), project.costs.get("magic_hour_reused_credits", 0))
