"""Offline starter acceptance tests. No developer .env or provider access required."""
from __future__ import annotations

import base64
from functools import lru_cache
import json
import os
from pathlib import Path
import wave

import pytest
from pydantic import ValidationError
import requests

from pipeline.composition_quality import sha
from pipeline.gemini_tts import INTERACTIONS_URL, write_pcm_wav
from pipeline.project_store import load_project
from pipeline.starter import __main__ as cli, engine, media, providers, setup
from pipeline.starter.brief import Brief, Scene, read_brief

SAMPLES = setup.ROOT / "examples" / "starter"
GOOGLE = "offline-speech-" + "a" * 16
ROUTER = "offline-writer-" + "b" * 16
CONFIG = setup.Settings(gemini_key=GOOGLE, openrouter_key=ROUTER)
tone = lru_cache(1)(media.demo_audio)


@pytest.fixture(autouse=True)
def no_live_providers(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("A real provider or local credentials file was accessed")
    monkeypatch.setattr(requests.Session, "send", deny)
    monkeypatch.setattr(cli, "local_settings", deny)
    for name in setup.PROVIDERS:
        monkeypatch.delenv(name, raising=False)


def sample(name="scripted"):
    return json.loads((SAMPLES / (name + ".json")).read_text(encoding="utf-8"))


def response(data, status=200):
    reply = requests.Response()
    reply.status_code = status
    reply._content = json.dumps(data).encode()
    return reply


def fake_provider(monkeypatch, *, accept=True, speech=None, story=None):
    """Exercise the adapters, not the network. Inspect the actual request bodies."""
    requests_seen = []
    scenes = [n["script"] for n in sample()["notes"]]

    def post(url, **kwargs):
        assert kwargs["allow_redirects"] is False and kwargs["timeout"]
        payload = kwargs["json"]
        for secret in (GOOGLE, ROUTER):
            assert secret not in url and secret not in json.dumps(payload)
        if url == providers.ROUTER:
            assert kwargs["headers"] == {"Authorization": "Bearer " + ROUTER}
            contract = payload["response_format"]["json_schema"]
            assert contract["strict"] and not contract["schema"]["additionalProperties"]
            step = contract["name"]
            requests_seen.append(step)
            assert step in ("Story", "Verdict")
            if step == "Story":
                assert payload["model"] == CONFIG.writer
                content = {"scenes": scenes} if story is None else story
            else:
                assert payload["model"] == CONFIG.reviewer
                assert json.loads(payload["messages"][1]["content"])["draft"]["scenes"]
                content = {"supported": accept}
            return response({"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(content)}}], "usage": {"total_tokens": 32, "cost": 0.02, "ignore": GOOGLE}})
        assert url == INTERACTIONS_URL
        assert kwargs["headers"]["x-goog-api-key"] == GOOGLE
        assert "Authorization" not in kwargs["headers"]
        assert payload["generation_config"]["speech_config"] == [{"voice": CONFIG.voice}]
        assert payload["model"] == CONFIG.tts and payload["store"] is False
        assert payload["response_format"] == {"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000}
        part = payload["input"][0]["content"][0]
        assert part["annotations"][0]["style"] == providers.DIRECTOR
        assert providers.DIRECTOR not in part["text"]
        requests_seen.append(part["text"])
        if speech is not None:
            return speech()
        return response({"status": "completed", "steps": [{"type": "model_output", "content": [{
            "type": "audio", "mime_type": "audio/l16;rate=24000",
            "data": base64.b64encode(tone()).decode()}]}], "usage": {"total_tokens_count": 120}})

    monkeypatch.setattr(requests, "post", post)
    return requests_seen


def assert_safe_project(folder, kind, beats, *, total=None):
    project = load_project(folder)
    assert project.status == "human_review_required"
    assert not project.episode["publishing_enabled"]
    assert project.review.final_status == "pending"
    assert not project.narration["human_listening_approved"]
    assert project.narration["kind"] == kind
    assert len(project.claims) == len(project.rights) == len(project.sources) == len(project.shots) == beats
    assert len(project.script.beats) == beats
    assert project.timeline["fps"] == 30
    end = 0
    for row, beat, source, claim in zip(project.timeline["beats"], project.script.beats, project.sources,
                                        project.claims, strict=True):
        assert beat.source_ids == [source.id] == claim.source_ids
        assert beat.claim_ids == [claim.id] and row["beat_id"] == beat.id
        assert row["start_frame"] == end
        end = row["end_frame_exclusive"]
    assert end == project.timeline["frames"]
    with wave.open(str(folder / "soundtrack.wav"), "rb") as wav:
        assert wav.getnframes() == end * media.SAMPLES
    qc = project.qc["technical"]
    assert qc["technical_passed"] and all(qc["checks"].values())
    if total is not None:
        assert qc["duration_seconds"] == pytest.approx(total, abs=0.05)
    for filename in ("preview.mp4", "soundtrack.wav", "poster.png"):
        assert sha(folder / filename) == project.episode["output_hashes"][filename]
    return project


def test_cli_demo_and_cache(tmp_path, capsys):
    command = ["demo", "--output", str(tmp_path)]
    assert cli.main(command) == 0
    folder, = tmp_path.glob("demo-*")
    project = assert_safe_project(folder, "test_tones", 3, total=18.9)
    assert project.episode["fixture"] and not project.episode["provider_requests"]
    assert cli.main(command) == 0 and "Reused:" in capsys.readouterr().out
    assert not list((tmp_path / "checkpoints").iterdir())


def test_notes_to_real_mp4_then_repair_without_respending(monkeypatch, tmp_path):
    calls = fake_provider(monkeypatch)
    brief = read_brief(SAMPLES / "brief.json")
    kwargs = dict(media_dir=SAMPLES, output=tmp_path, settings=CONFIG, allow_paid_calls=5)
    result = engine.generate(brief, **kwargs)
    assert result.calls_sent == 5
    project = assert_safe_project(result.folder, "gemini", 3, total=18.9)
    assert calls == ["Story", "Verdict", *[beat.narration for beat in project.script.beats]]
    assert project.episode["fact_review"] == "independent_model_pass"
    assert project.episode["provider_requests"][0]["usage"] == {"total_tokens": 32, "cost": 0.02}
    assert project.narration["voice"] == CONFIG.voice
    assert engine.generate(brief, **kwargs).reused_video
    result.video.write_bytes(b"interrupted export")
    repaired = engine.generate(brief, **kwargs)
    assert repaired.calls_sent == 0 and not repaired.reused_video
    assert len(calls) == 5
    rebuilt = assert_safe_project(result.folder, "gemini", 3)
    assert all(row["cached"] for row in rebuilt.episode["provider_requests"])
    for path in tmp_path.rglob("*.json"):
        raw = path.read_text()
        assert GOOGLE not in raw and ROUTER not in raw and str(tmp_path) not in raw


def test_local_script_with_an_owned_clip(tmp_path):
    data = sample()
    data["notes"] = data["notes"][:1]
    data["format"] = "tutorial"
    data["theme"] = "paper"
    # Use only our own generated offline media. No footage or voice files are distributed.
    clip = engine.demo(tmp_path / "demo").video
    data["notes"][0]["clip"] = {"filename": clip.name, "sha256": sha(clip), "rights": "owned",
                                "attribution": "Test footage", "start_seconds": 1.25}
    path = clip.parent / "new brief.json"
    path.write_text(json.dumps(data))
    audio = tmp_path / "01.wav"
    write_pcm_wav(audio, tone())
    assert cli.main(["generate", str(path), "--voice-dir", str(tmp_path),
                     "--output", str(tmp_path)]) == 0
    folder, = tmp_path.glob("local-*")
    project = assert_safe_project(folder, "supplied_audio", 1)
    assert not project.episode["fixture"] and project.episode["provider_requests"] == []
    assert project.script_profile.format == "tutorial"
    assert project.shots[0].asset_type == "provided_clip"
    assert project.rights[0]["sha256"] == sha(clip)
    assert project.shots[0].source_in_seconds == 1.25
    assert project.narration["take_sha256"] == [sha(audio)]
    assert (folder / "soundtrack.wav").read_bytes() != (clip.parent / "soundtrack.wav").read_bytes()
    audio.write_bytes(b"damaged")
    with pytest.raises(setup.Problem, match="readable WAV"):
        engine.render_local(read_brief(path), media_dir=path.parent, output=tmp_path, voice_dir=tmp_path)


def test_cli_scripted_only_contacts_google(monkeypatch, tmp_path, capsys):
    calls = fake_provider(monkeypatch)
    monkeypatch.setattr(cli, "local_settings", lambda: {"GEMINI_API_KEY": GOOGLE})
    data = sample()
    data["notes"] = data["notes"][:1]
    data["topic"] = "Waveforms"
    path = tmp_path / "script.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["generate", str(path), "--allow-paid-calls", "1", "--output", str(tmp_path)]) == 0
    folder, = tmp_path.glob("draft-*")
    project = assert_safe_project(folder, "gemini", 1)
    assert project.episode["fact_review"] == "not_automated"
    assert calls == [data["notes"][0]["script"]["narration"]]
    text = capsys.readouterr()
    assert GOOGLE not in text.out + text.err


@pytest.mark.parametrize("name,limit", [("brief", 5), ("scripted", 3)])
def test_plan_does_not_read_keys_or_modify_files(name, limit, tmp_path, capsys):
    args = ["generate", str(SAMPLES / f"{name}.json"), "--output", str(tmp_path)]
    assert cli.main(args) == 0 and f"--allow-paid-calls {limit}" in capsys.readouterr().out
    assert cli.main([*args, "--allow-paid-calls", "0"]) == 0
    assert cli.main([*args, "--allow-paid-calls", str(limit - 1)]) == 1
    assert not list(tmp_path.iterdir())


def test_doctor_reports_every_missing_tool(monkeypatch):
    monkeypatch.setattr(setup.shutil, "which", lambda *_: None)
    monkeypatch.setattr(setup.metadata, "version", lambda name: "0.1")
    errors = "\n".join(setup.check_runtime())
    assert all(key in errors for key in (*setup.PACKAGES, "ffmpeg", "ffprobe"))
    assert cli.main(["doctor"]) == 1


def test_init_keeps_existing_keys_and_local_settings_never_mutates_environ(tmp_path, monkeypatch):
    assert setup.init_env(tmp_path)
    dotfile = tmp_path / ".env"
    if os.name != "nt":
        assert dotfile.stat().st_mode & 0o077 == 0
    assert setup.Settings.from_mapping(setup.local_settings(tmp_path)) == setup.Settings()
    dotfile.write_text("GEMINI_API_KEY=unchanged\nSTARTER_WRITER_MODEL=org/write\n"
                       "UNRELATED=skip\nOPENROUTER_API_KEY=" + ROUTER)
    before = dotfile.read_bytes()
    assert not setup.init_env(tmp_path) and dotfile.read_bytes() == before
    monkeypatch.setenv("GEMINI_API_KEY", GOOGLE)
    values = setup.local_settings(tmp_path)
    assert values["GEMINI_API_KEY"] == GOOGLE and values["OPENROUTER_API_KEY"] == ROUTER
    assert "UNRELATED" not in values and "OPENROUTER_API_KEY" not in os.environ
    assert setup.Settings.from_mapping(values).writer == "org/write"
    assert GOOGLE not in repr(CONFIG) and ROUTER not in repr(CONFIG)


@pytest.mark.parametrize("setting,writing", [
    (setup.Settings(), False),
    (setup.Settings(gemini_key="replace-this-key-please"), False),
    (setup.Settings(gemini_key=GOOGLE, openrouter_key=GOOGLE), True),
    (setup.Settings(gemini_key=GOOGLE, tts="../../../escape"), False),
    (setup.Settings(gemini_key=GOOGLE, voice=GOOGLE), False),
    (setup.Settings(gemini_key=GOOGLE), True),
    (setup.Settings(gemini_key=GOOGLE, openrouter_key=ROUTER, writer=CONFIG.reviewer), True),
])
def test_private_setting_validation(setting, writing):
    with pytest.raises(setup.Problem) as err:
        setting.validate(writing)
    assert GOOGLE not in str(err.value) and ROUTER not in str(err.value)


def test_offline_flags_never_enable_spending_even_with_config(tmp_path):
    brief = read_brief(SAMPLES / "brief.json")
    with pytest.raises(setup.Problem, match="Authorize"):
        engine.generate(brief, media_dir=tmp_path, output=tmp_path, settings=CONFIG)
    with pytest.raises(setup.Problem, match="fully scripted"):
        engine.render_local(brief, media_dir=tmp_path, output=tmp_path, voice_dir=tmp_path)
    with pytest.raises(SystemExit):
        cli.main(["generate", "x", "--voice-dir", "x", "--allow-paid-calls", "5"])
    assert not list(tmp_path.iterdir())


def test_no_secret_in_errors_or_provider_prompts(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["generate", "x", "--api-key", GOOGLE])
    bad = sample()
    bad[GOOGLE] = ROUTER
    path = tmp_path / "brief.json"
    path.write_text(json.dumps(bad))
    assert cli.main(["generate", str(path)]) == 1
    output = capsys.readouterr()
    assert GOOGLE not in output.err + output.out and ROUTER not in output.err + output.out
    bad = sample()
    bad["topic"] = GOOGLE
    with pytest.raises(setup.Problem, match="credentials"):
        engine.generate(Brief.model_validate(bad), media_dir=tmp_path, output=tmp_path, settings=CONFIG,
                        allow_paid_calls=3)


@pytest.mark.parametrize("field,value", [
    ("source_url", "http://example.org/doc"),
    ("source_url", "https://somebody:login@example.org/doc"),
    ("source_url", "https://example.org/doc?key=secret"),
    ("evidence", "Do not include api_key=12345678 in the project."),
    ("evidence", "very short"),
    ("script", None),
])
def test_invalid_source_or_mixed_mode(field, value):
    data = sample()
    data["notes"][0][field] = value
    with pytest.raises(ValidationError):
        Brief.model_validate(data)


def test_bounded_writing_and_typography():
    scene = sample()["notes"][0]["script"]
    assert Scene.model_validate(dict(scene, headline="Speed — what’s that?")).headline == "Speed - what's that?"
    for change in ({"labels": ["Loud", "loud"]}, {"narration": "one " * 46}, {"layout": "unsupported"}):
        with pytest.raises(ValidationError):
            Scene.model_validate({**scene, **change})


def test_missing_mismatched_or_unapproved_clip_prevents_generation(monkeypatch, tmp_path):
    data = sample("brief")
    clip = {"filename": "owned.mp4", "sha256": "0" * 64, "rights": "owned", "attribution": "Our studio"}
    data["notes"][0]["clip"] = clip
    calls = fake_provider(monkeypatch)
    for key, value in (("rights", "pending"), ("filename", "../owned.mp4"), ("sha256", "wrong")):
        with pytest.raises(ValidationError):
            Brief.model_validate(sample_with_clip({**clip, key: value}))
    brief = Brief.model_validate(data)
    for exists in (False, True):
        if exists:
            (tmp_path / "owned.mp4").write_bytes(b"mismatched")
        with pytest.raises(setup.Problem, match="matching"):
            engine.generate(brief, media_dir=tmp_path, output=tmp_path, settings=CONFIG, allow_paid_calls=5)
    assert not calls


def sample_with_clip(clip):
    data = sample()
    data["notes"][0]["clip"] = clip
    return data


@pytest.mark.parametrize("verdict", [False, "yes", 1])
def test_writer_requires_real_boolean_pass_before_speech(monkeypatch, tmp_path, verdict):
    calls = fake_provider(monkeypatch, accept=verdict)
    with pytest.raises(setup.Problem):
        engine.generate(read_brief(SAMPLES / "brief.json"), media_dir=SAMPLES, output=tmp_path,
                        settings=CONFIG, allow_paid_calls=5)
    assert calls == ["Story", "Verdict"] and not list(tmp_path.rglob("*.wav"))


@pytest.mark.parametrize("story", [{"scenes": []}, {"scenes": [sample()["notes"][1]["script"]]}, {}])
def test_writer_must_match_notes(monkeypatch, tmp_path, story):
    calls = fake_provider(monkeypatch, story=story)
    with pytest.raises(setup.Problem):
        engine.generate(read_brief(SAMPLES / "brief.json"), media_dir=SAMPLES, output=tmp_path,
                        settings=CONFIG, allow_paid_calls=5)
    assert calls == ["Story"]


@pytest.mark.parametrize("status", [302, 401, 429, 500, 200])
def test_unknown_or_incomplete_result_stops_repeat_calls(monkeypatch, tmp_path, status):
    calls = fake_provider(monkeypatch, speech=lambda: response({"status": "failed", "error": GOOGLE}, status))
    brief = read_brief(SAMPLES / "scripted.json")
    for attempt in range(2):
        with pytest.raises(setup.Problem, match="billing") as error:
            engine.generate(brief, media_dir=SAMPLES, output=tmp_path, settings=CONFIG, allow_paid_calls=3)
        assert GOOGLE not in str(error.value)
        assert len(calls) == 1
    pending, = tmp_path.rglob("*.pending")
    assert pending.read_text() == "Narration"


def test_failed_writer_redacts_body_and_blocks_replay(monkeypatch, tmp_path):
    sent = []
    def fail(*args, **kwargs):
        sent.append(True)
        raise requests.Timeout(ROUTER)
    monkeypatch.setattr(requests, "post", fail)
    for attempt in range(2):
        with pytest.raises(setup.Problem, match="billing") as err:
            providers.Calls(tmp_path, 5).script(read_brief(SAMPLES / "brief.json"), CONFIG)
        assert ROUTER not in str(err.value)
    assert len(sent) == 1


def test_stop_on_changed_voice_checkpoint(monkeypatch, tmp_path):
    requests_seen = fake_provider(monkeypatch)
    text = sample()["notes"][0]["script"]["narration"]
    path = providers.Calls(tmp_path, 1).speech(text, CONFIG)
    path.write_bytes(b"changed")
    with pytest.raises(setup.Problem, match="Cached voice changed"):
        providers.Calls(tmp_path, 1).speech(text, CONFIG)
    assert requests_seen == [text]


def test_package_is_reproducible_and_excludes_runtime_data(tmp_path):
    from scripts import package_starter
    import shutil
    import zipfile

    # Assemble a private fake workspace to prove the exporter never globs it.
    root = tmp_path / "source"
    for name in package_starter.FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(setup.ROOT / name, root / name)
    for name in (".env", ".env.example", "pipeline/private_notes.py", "output/video.mp4",
                 "examples/starter/my-brief.json", "notes.md", "research/archive.json"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(GOOGLE)
    first = tmp_path / "first.zip"
    digest = package_starter.package(first, root)
    assert digest == sha(first) == package_starter.package(tmp_path / "second.zip", root)
    with zipfile.ZipFile(first) as archive:
        from scripts.verify_starter import inventory
        inventory(archive)
        for name in archive.namelist():
            assert GOOGLE.encode() not in archive.read(name)
    with pytest.raises(FileExistsError):
        package_starter.package(first, root)
    (root / "docs/QUICKSTART.md").write_text("GEMINI_API_KEY=" + GOOGLE)
    with pytest.raises(ValueError, match="private content"):
        package_starter.package(tmp_path / "blocked.zip", root)
    assert not (tmp_path / "blocked.zip").exists()


def test_silent_first_take_stops_further_requests(monkeypatch, tmp_path):
    item = {"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000,
            "data": base64.b64encode(bytes(5 * 24000 * 2)).decode()}
    calls = fake_provider(monkeypatch, speech=lambda: response({"output_audio": item}))
    with pytest.raises(setup.Problem, match="silent"):
        engine.generate(read_brief(SAMPLES / "scripted.json"), media_dir=SAMPLES, output=tmp_path,
                        settings=CONFIG, allow_paid_calls=3)
    assert len(calls) == 1


def test_tts_reassembles_all_audio_chunks_in_order(monkeypatch, tmp_path):
    def chunk(pcm):
        return {"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000,
                "data": base64.b64encode(pcm).decode()}

    def reply():
        return response({"status": "completed", "steps": [
            {"type": "user_input", "content": [chunk(b"ignore")]},
            {"type": "model_output", "content": [chunk(tone()[:96000]), chunk(tone()[96000:])]},
        ]})
    calls = fake_provider(monkeypatch, speech=reply)
    path = providers.Calls(tmp_path, 1).speech("A test with two parts.", CONFIG)
    with wave.open(str(path), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == tone()
    assert len(calls) == 1


def test_configuration_check_never_sends_or_prints_keys(monkeypatch, capsys):
    script = ["check", str(SAMPLES / "scripted.json")]
    notes = ["check", str(SAMPLES / "brief.json")]
    monkeypatch.setattr(cli, "local_settings", lambda: {"GEMINI_API_KEY": GOOGLE})
    assert cli.main(script) == 0 and cli.main(notes) == 1
    first = capsys.readouterr()
    assert "OPENROUTER_API_KEY" in first.err
    monkeypatch.setattr(cli, "local_settings", lambda: {"GEMINI_API_KEY": GOOGLE, "OPENROUTER_API_KEY": ROUTER})
    assert cli.main(notes) == 0
    second = capsys.readouterr()
    assert "No provider contacted" in second.out
    assert not any(k in first.out + first.err + second.out + second.err for k in (GOOGLE, ROUTER))


def test_abbreviated_flag_cannot_opt_into_paid_requests():
    with pytest.raises(SystemExit) as err:
        cli.main(["generate", str(SAMPLES / "scripted.json"), "--allow", "3"])
    assert err.value.code == 2


def test_actual_short_clip_stops_before_second_speech(tmp_path, monkeypatch):
    # The clip clears the four-second minimum but cannot cover a 6s voice + pause.
    import subprocess
    clip = tmp_path / "footage.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=blue:size=1280x720:rate=30:duration=5", "-c:v", "libx264",
                    "-threads", "2", "-preset", "ultrafast", str(clip)], check=True, timeout=20)
    data = sample()
    data["notes"][0]["clip"] = {"filename": clip.name, "sha256": sha(clip), "rights": "owned",
                                "attribution": "Fixture", "start_seconds": .5}
    calls = fake_provider(monkeypatch)
    kwargs = dict(output=tmp_path / "draft", media_dir=tmp_path, settings=CONFIG, allow_paid_calls=3)
    with pytest.raises(setup.Problem, match="Clip 1 needs"):
        engine.generate(Brief.model_validate(data), **kwargs)
    assert calls == [data["notes"][0]["script"]["narration"]]
    # False metadata must not let a genuinely incomplete excerpt through.
    monkeypatch.setattr(media, "_probe", lambda path: ({"duration": "25", "width": 1280, "height": 720}, {}))
    with pytest.raises(setup.Problem, match="cannot decode"):
        engine.generate(Brief.model_validate(data), **kwargs)
    assert len(calls) == 1


def test_render_stages_are_unique_and_failures_leave_previous_files(monkeypatch, tmp_path):
    stages = []
    def fail(brief, clips, rows, pcm, stage, **kwargs):
        assert stage.parent == tmp_path and stage.name.startswith(".render-")
        stages.append(stage)
        (stage / "preview.mp4").write_bytes(b"incomplete")
        raise setup.Problem("Simulated encoding failure.")
    monkeypatch.setattr(engine, "assemble", fail)
    with engine.locked_output(tmp_path):
        with pytest.raises(setup.Problem, match="busy"):
            engine.demo(tmp_path)
    with pytest.raises(setup.Problem, match="Simulated"):
        engine.demo(tmp_path)
    folder, = tmp_path.glob("demo-*")
    for name in engine.ARTIFACTS.values():
        (folder / name).write_bytes(b"prior")
    with pytest.raises(setup.Problem, match="Simulated"):
        engine.demo(tmp_path)
    assert len(set(stages)) == 2 and not any(p.exists() for p in stages)
    assert all((folder / name).read_bytes() == b"prior" for name in engine.ARTIFACTS.values())


@pytest.mark.parametrize("reading", [False, True])
def test_watchdog_covers_stuck_ffmpeg_pipe_and_suppresses_diagnostics(reading, capsys):
    import sys
    import time
    private = "untrusted-error-detail"
    cmd = [sys.executable, "-I", "-c", f"import sys,time;print('{private}',file=sys.stderr);time.sleep(30)"]
    start = time.monotonic()
    with pytest.raises(setup.Problem, match="timed out") as failure:
        with media._process(cmd, timeout=.3, reading=reading) as child:
            if reading:
                child.stdout.read(4096)
            else:
                child.stdin.write(bytes(4_000_000))
    assert time.monotonic() - start < 8
    assert child.poll() is not None
    assert private not in str(failure.value) + str(capsys.readouterr())


def test_bounded_decoder_error_and_output(monkeypatch, capsys):
    import sys
    for code in ["import sys;print('private-token',file=sys.stderr);sys.exit(1)",
                 "print('private-token'*5000)", "import time;time.sleep(30)"]:
        with pytest.raises(setup.Problem) as failure:
            media._capture([sys.executable, "-I", "-c", code], timeout=.4, limit=100)
        assert "private-token" not in str(failure.value) + str(capsys.readouterr())


@pytest.mark.parametrize("bad", ["not-wav", "truncated", "rate", "silent", "short", "long"])
def test_check_voice_dir_uses_render_validation(tmp_path, capsys, bad):
    brief = sample()
    brief["notes"] = brief["notes"][:1]
    path = tmp_path / "script.json"
    path.write_text(json.dumps(brief))
    take = tmp_path / "01.wav"
    write_pcm_wav(take, tone())
    args = ["check", str(path), "--voice-dir", str(tmp_path)]
    assert cli.main(args) == 0
    if bad == "not-wav":
        take.write_bytes(b"not a wave")
    elif bad == "truncated":
        take.write_bytes(take.read_bytes()[:-10])
    elif bad == "rate":
        write_pcm_wav(take, tone(), sample_rate=16000)
    else:
        write_pcm_wav(take, {"silent": bytes(len(tone())), "short": tone()[:48000],
                             "long": tone()*3 + tone()[:96000]}[bad])
    assert cli.main(args) == 1
    message = capsys.readouterr().err
    with pytest.raises(setup.Problem) as failure:
        engine.render_local(read_brief(path), media_dir=tmp_path, voice_dir=tmp_path, output=tmp_path / "out")
    assert str(failure.value) in message and "Voice 1" in message


@pytest.mark.parametrize("missing", ["scale", "fps"])
def test_doctor_requires_full_file_audit_filters(monkeypatch, capsys, missing):
    original = setup.subprocess.check_output

    def incomplete(argv, **kwargs):
        value = original(argv, **kwargs)
        if "-filters" in argv:
            lines = [line for line in value.splitlines() if line.split()[1:2] != [missing]]
            return "\n".join(lines + [f" .. different V->V This mentions {missing} in the description"])
        return value

    monkeypatch.setattr(setup.subprocess, "check_output", incomplete)
    assert cli.main(["doctor"]) == 1
    assert f"needs: {missing}\n" in capsys.readouterr().err


def test_pending_names_marker_after_local_storage_error(monkeypatch, tmp_path):
    sent = fake_provider(monkeypatch)
    text = "An offline checkpoint test."
    original = Path.replace

    def fail(self, target):
        if self.suffix == ".tmp" and self.name.startswith("speech-"):
            raise OSError(GOOGLE)
        return original(self, target)

    monkeypatch.setattr(Path, "replace", fail)
    for _ in range(2):
        with pytest.raises(setup.Problem) as exc:
            providers.Calls(tmp_path, 1).speech(text, CONFIG)
        marker, = tmp_path.glob("*.pending")
        assert marker.name in str(exc.value) and "billing" in str(exc.value)
        assert GOOGLE not in str(exc.value)
    assert sent == [text]


def test_footage_replacement_after_preflight_cannot_change_render(monkeypatch, tmp_path):
    import subprocess

    paths = [tmp_path / (color + ".mp4") for color in ("red", "blue")]
    for color, path in zip(("red", "blue"), paths, strict=True):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        f"color={color}:size=1280x720:rate=30:duration=7", "-c:v", "libx264",
                        "-threads", "2", "-preset", "ultrafast", str(path)], check=True, timeout=20)
    approved, swap = paths
    expected = sha(approved)
    data = sample()
    data["notes"] = data["notes"][:1]
    data["notes"][0]["clip"] = {"filename": approved.name, "sha256": expected, "rights": "owned",
                                "attribution": "Test red"}
    write_pcm_wav(tmp_path / "01.wav", tone())
    validate, encode = media._check_excerpt, media._clip_frames
    consumed = []

    def mutate(*args):
        validate(*args)
        # In-place edits defeat a hard link and do not depend on rename semantics.
        approved.write_bytes(swap.read_bytes())

    def record(path, *args):
        consumed.append((path, sha(path)))
        return encode(path, *args)

    monkeypatch.setattr(media, "_check_excerpt", mutate)
    monkeypatch.setattr(media, "_clip_frames", record)
    root = tmp_path / "out"
    draft = engine.render_local(Brief.model_validate(data), media_dir=tmp_path, voice_dir=tmp_path, output=root)
    assert sha(approved) == sha(swap) != expected
    pixel = media._capture([*media._excerpt(draft.video, 1), "-frames:v", "1", "-vf", "scale=1:1",
                            "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"])
    assert pixel[0] > 200 and pixel[2] < 30  # red, not replacement blue
    assert len(consumed) == 1 and consumed[0][1] == expected
    staged = consumed[0][0]
    assert staged != approved and staged.parent.name.startswith(".inputs-")
    assert not staged.exists() and not list(root.glob(".inputs-*"))
    assert load_project(draft.folder).rights[0]["sha256"] == expected


def test_real_mp4_recovers_after_output_move_before_manifest(monkeypatch, tmp_path):
    calls = fake_provider(monkeypatch)
    data = sample()
    data["notes"] = data["notes"][:1]
    spec = Brief.model_validate(data)
    options = dict(media_dir=tmp_path, output=tmp_path, settings=CONFIG, allow_paid_calls=1)
    original = Path.replace

    def interrupt(path, target):
        if path.name == "episode_project.json" and target.parent.name.startswith("draft-"):
            raise KeyboardInterrupt
        return original(path, target)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "replace", interrupt)
        with pytest.raises(KeyboardInterrupt):
            engine.generate(spec, **options)
    folder, = tmp_path.glob("draft-*")
    assert not (folder / "episode_project.json").exists()
    assert (folder / ".promoting" / "episode_project.json").is_file()
    digest = sha(folder / "preview.mp4")
    monkeypatch.setattr(engine, "assemble", lambda *_a, **_kw: pytest.fail("unnecessary re-encode"))
    result = engine.generate(spec, **options)
    assert sha(result.video) == digest and result.reused_video
    assert len(calls) == 1 and result.calls_sent == 0
    assert_safe_project(result.folder, "gemini", 1, total=6.3)


@pytest.mark.parametrize("defect", ["near-silent", "click", "dc", "short-burst"])
def test_effective_silence_stops_local_and_mock_speech(monkeypatch, tmp_path, defect):
    pcm = {"near-silent": b"\x02\x00\xfe\xff" * 72000,
           "click": bytes(48000) + b"\xff\x7f" + bytes(239998),
           "dc": b"\x00\x20" * 144000,
           "short-burst": tone()[:4800] + bytes(283200)}[defect]
    for i in range(1, 4):
        write_pcm_wav(tmp_path / f"{i:02}.wav", pcm if i == 1 else tone())
    spec = read_brief(SAMPLES / "scripted.json")
    with pytest.raises(setup.Problem, match="Voice 1"):
        media.timeline(spec, [n.script for n in spec.notes], engine._takes(spec, tmp_path), {})
    seen = fake_provider(monkeypatch, speech=lambda: response({"output_audio": {
        "type": "audio", "mime_type": "audio/l16", "sample_rate": 24000,
        "data": base64.b64encode(pcm).decode()}}))
    for _ in range(2):
        with pytest.raises(setup.Problem, match="Voice 1"):
            engine.generate(spec, media_dir=SAMPLES, output=tmp_path, settings=CONFIG, allow_paid_calls=3)
    assert len(seen) == 1


@pytest.mark.parametrize("case", ["moved-pair", "old", "orphan", "edited", "corrupt"])
def test_speech_receipt_must_match_request_and_audio(monkeypatch, tmp_path, case):
    seen = fake_provider(monkeypatch)
    synth = lambda text: providers.Calls(tmp_path, 1).speech(text, CONFIG)
    first = synth("First distinct sentence.")
    other = synth("Something completely different.")
    receipt = first.with_suffix(".json")
    if case == "moved-pair":
        first.write_bytes(other.read_bytes())
        receipt.write_bytes(other.with_suffix(".json").read_bytes())
    elif case == "old":
        receipt.write_text(json.dumps({"sha256": sha(first), "usage": {}}))
    elif case == "orphan":
        receipt.unlink()
    elif case == "edited":
        first.write_bytes(first.read_bytes()[:-4])
        obj = json.loads(receipt.read_bytes())
        obj["sha256"] = sha(first)
        receipt.write_text(json.dumps(obj))
    else:
        receipt.write_bytes(b"{")
    for _ in range(2):
        with pytest.raises(setup.Problem, match="voice|speech"):
            synth("First distinct sentence.")
    assert len(seen) == 2


@pytest.mark.parametrize("marker", ["pipeline/worker.py", ".env.worker"])
def test_shared_checkout_keeps_starter_and_worker_settings_separate(tmp_path, marker, monkeypatch):
    marker_path = tmp_path / marker
    marker_path.parent.mkdir(exist_ok=True)
    marker_path.touch()
    legacy = tmp_path / ".env"
    legacy.write_text("GEMINI_API_KEY=synthetic-worker\n")
    for name in setup.PROVIDERS:
        monkeypatch.delenv(name, raising=False)
    assert not setup.local_settings(tmp_path)["GEMINI_API_KEY"]
    assert setup.init_env(tmp_path)
    dedicated = tmp_path / ".env.starter"
    assert dedicated.is_file()
    dedicated.write_text("GEMINI_API_KEY=synthetic-starter\n")
    assert not setup.init_env(tmp_path)
    assert setup.local_settings(tmp_path)["GEMINI_API_KEY"] == "synthetic-starter"
    assert legacy.read_text() == "GEMINI_API_KEY=synthetic-worker\n"
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert setup.local_settings(tmp_path)["GEMINI_API_KEY"] == ""
