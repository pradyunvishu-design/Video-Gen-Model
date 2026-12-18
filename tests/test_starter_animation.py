"""Operator-side image-to-video checks. Nothing in this file needs a live account."""
import hashlib
import io
import json
from pathlib import Path
import subprocess

import pytest
from PIL import Image
from pydantic import ValidationError

from pipeline.animation_credits import LEDGER_NAME
from pipeline.composition_quality import sha
from pipeline.gemini_tts import write_pcm_wav
from pipeline.project_store import load_project
from pipeline.starter import __main__ as cli, animations as a, engine, magic_hour as mh, media
from pipeline.starter.brief import Animation, Brief
from pipeline.starter.setup import Problem, ROOT, Settings

KEY = "synthetic-animation-" + "x" * 12
OTHER = "synthetic-animation-" + "y" * 12
PRIVATE = "never-print-provider-diagnostic"
CONF = Settings(magic_hour_key=KEY)
UPLOAD = {"items": [{"file_path": "api-assets/images/approved.png",
                      "upload_url": "https://media.invalid/upload?sig=" + PRIVATE}]}
CREATED = {"id": "project-1", "credits_charged": 96}
DONE = {"id": CREATED["id"], "status": "complete", "credits_charged": 96,
        "downloads": [{"url": "https://media.invalid/out?sig=" + PRIVATE}]}


@pytest.fixture(autouse=True)
def forbid_live(monkeypatch, tmp_path_factory):
    sandbox = tmp_path_factory.mktemp("fake-operator")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: sandbox))
    a.enroll(CONF, new=True)
    def fail(*args, **kwargs):
        pytest.fail("Network or .env access")
    monkeypatch.setattr(mh.socket, "getaddrinfo", fail)
    monkeypatch.setattr(mh.socket.socket, "connect", fail)
    monkeypatch.setattr(cli, "local_settings", fail)


@pytest.fixture
def spec(tmp_path):
    seed = tmp_path / "seed.png"
    Image.new("RGB", (1280, 720), "#345678").save(seed)
    return Animation(profile="ltx_480p_test_v1", seconds=4, filename=seed.name, sha256=sha(seed),
                     rights="owned", attribution="Original illustration", approved_for_upload=True,
                     action="A floating boat rises with the water.", purpose="Show a change in water level.")


def brief(spec):
    data = json.loads((ROOT / "examples/starter/scripted.json").read_text(encoding="utf-8"))
    data["topic"] = "Floating objects"
    data["notes"] = data["notes"][:1]
    data["notes"][0].update(animation=spec.model_dump(), evidence="A floating boat rises with the water.",
                            source_url="https://example.org/example")
    data["notes"][0]["script"].update(narration="As the water rises, the boat rises too.",
                                      headline="A rising boat", labels=["Water", "Boat"])
    return Brief.model_validate(data)


def transport(monkeypatch, replies):
    seen = []

    def fake(method, url, **kw):
        seen.append((method, url, kw))
        if not replies:
            pytest.fail("Unexpected request or replay")
        response = replies.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response if isinstance(response, bytes) else json.dumps(response).encode()

    monkeypatch.setattr(mh, "_transfer", fake)
    return seen


def create(monkeypatch, *responses):
    return transport(monkeypatch, [{"credits": 400}, UPLOAD, b"", *responses])


def jobs(root, config=CONF):
    return a.Jobs(root, config, create=True)


def run(tmp_path, spec, cap=96):
    return jobs(tmp_path).finish({1: spec}, tmp_path, cap, {})


@pytest.mark.parametrize("seconds", [True, False, 3, 5, 4.0, "4", None])
def test_duration_must_be_exact_before_any_request(spec, seconds):
    with pytest.raises(ValidationError):
        Animation.model_validate(dict(spec.model_dump(), seconds=seconds))
    with pytest.raises(Problem):
        mh.MagicHour(KEY).create("api-assets/seed.png", spec.action, seconds)


@pytest.mark.parametrize("value", [True, -1, 0, 95, float("inf"), 96.0, "96"])
def test_separate_ceiling_stops_before_even_narration(spec, tmp_path, value):
    with pytest.raises(Problem):
        engine.generate(brief(spec), media_dir=tmp_path, output=tmp_path, allow_paid_calls=1,
                        settings=Settings(gemini_key="google-" + "t" * 16, magic_hour_key=KEY),
                        allow_animation_credits=value)
    assert not list(tmp_path.rglob("*.pending"))


def test_plan_only_and_explicit_caps(spec, tmp_path, capsys):
    path = tmp_path / "test.json"
    path.write_text(brief(spec).model_dump_json())
    args = ["generate", str(path), "--output", str(tmp_path / "out")]
    assert cli.main(args) == 0
    assert "96 credits estimated" in capsys.readouterr().out
    assert cli.main([*args, "--allow-animation-credits", "96"]) == 0
    assert cli.main([*args, "--allow-paid-calls", "1"]) == 1
    with pytest.raises(Problem, match="off"):
        engine.render_local(brief(spec), media_dir=tmp_path, output=tmp_path, voice_dir=tmp_path)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("failure", [TimeoutError(PRIVATE), ConnectionError(PRIVATE), b"{}",
                                     b'{"id":"bad id"}', b'{"id":"one","id":"two"}', b"not json"])
def test_ambiguous_request_tombstone_and_confirmed_rejection(monkeypatch, tmp_path, spec, failure):
    seen = create(monkeypatch, failure)
    with pytest.raises(Problem, match="uncertain") as exc:
        run(tmp_path, spec)
    request = a.identity(spec)
    current = jobs(tmp_path)
    row = current.receipt(request)
    assert row["state"] == "unknown" and row["reserved_credits"] == 96
    (current.folder / (request + ".json")).unlink()
    for next_spec in (spec, spec.model_copy(update={"action": "Water falls beneath the boat."})):
        with pytest.raises(Problem, match="Unknown"):
            run(tmp_path, next_spec, 400)
    current.resolve(request, "b"*64, rejected_credits=17)
    assert jobs(tmp_path).receipt(request)["reserved_credits"] == 17
    with pytest.raises(Problem, match="rejected"):
        run(tmp_path, spec)
    assert len(seen) == 4 and PRIVATE not in str(exc.value)
    for path in current.folder.iterdir():
        assert all(value not in path.read_text() for value in (PRIVATE, KEY, spec.action))


def test_interrupted_create_accepted_recovery_cli(monkeypatch, tmp_path, spec, capsys):
    seen = create(monkeypatch, KeyboardInterrupt(), {"status": "processing"},
                  {"status": "error", "credits_charged": 0})
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, spec)
    monkeypatch.setattr(cli, "local_settings", lambda: {"MAGIC_HOUR_API_KEY": KEY})
    request = a.identity(spec)
    args = ["--output", str(tmp_path)]
    assert cli.main(["animation-status", *args]) == 0
    assert request + " unknown" in capsys.readouterr().out
    assert cli.main(["animation-resolve", request, "--project-id", "verified", "--evidence-sha256", "d"*64, *args]) == 0
    assert len(seen) == 4
    for status in ["accepted", "rejected"]:
        assert cli.main(["animation-collect", request, *args]) == 1
        row = jobs(tmp_path).receipt(request)
        assert row["state"] == status and row["project_id"] == "verified"
    assert row["reserved_credits"] == 96 and not row["settled"]
    assert cli.main(["animation-resolve", request, "--rejected-credits", "0",
                     "--evidence-sha256", "c"*64, *args]) == 0
    row = jobs(tmp_path).receipt(request)
    assert row["reserved_credits"] == 0 and row["settled"] and row["project_id"] == "verified"
    with pytest.raises(Problem, match="rejected"):
        run(tmp_path, spec)
    assert [s[0] for s in seen] == ["GET", "POST", "PUT", "POST", "GET", "GET"]
    assert all(s[1].endswith("/verified") for s in seen[-2:])
    assert KEY not in str(capsys.readouterr())


@pytest.mark.parametrize("bad", [None, True, -1, 1.5, "96"])
def test_malformed_charge_keeps_id_even_after_restart(monkeypatch, tmp_path, spec, bad):
    seen = create(monkeypatch, dict(CREATED, credits_charged=bad), {"status": "complete"},
                  {"status": "processing"}, {"status": "canceled", "credits_charged": 11})
    request = a.identity(spec)
    for why in ["charge", "charge", "pending"]:
        with pytest.raises(Problem, match=why):
            run(tmp_path, spec)
        row = jobs(tmp_path).receipt(request)
        assert row["reserved_credits"] == 96 and row["accounting_uncertain"]
        assert row["project_id"] == "project-1"
    with pytest.raises(Problem, match="rejected"):
        run(tmp_path, spec)
    assert jobs(tmp_path).receipt(request)["reserved_credits"] == 96
    assert jobs(tmp_path).receipt(request)["credits_charged"] == 11
    assert len(seen) == 7


def test_overrun_permanently_freezes_even_larger_future_allowance(monkeypatch, tmp_path, spec):
    seen = create(monkeypatch, CREATED, {"status": "error", "credits_charged": 105})
    with pytest.raises(Problem, match="rejected"):
        run(tmp_path, spec)
    with pytest.raises(Problem, match="frozen"):
        run(tmp_path, spec.model_copy(update={"action": "Boat sinks back down."}), 500)
    assert len(seen) == 5


def test_key_binding_and_private_http_headers(monkeypatch, tmp_path, spec):
    seen = create(monkeypatch, CREATED, {"status": "queued"})
    with pytest.raises(Problem, match="pending"):
        run(tmp_path, spec)
    with pytest.raises(Problem, match="different"):
        jobs(tmp_path, Settings(magic_hour_key=OTHER))
    with pytest.raises(Problem):
        Settings(gemini_key=KEY, magic_hour_key=KEY).validate_animation()
    assert len(seen) == 5 and KEY not in repr(CONF) + repr(mh.MagicHour(KEY))
    for method, url, kwargs in seen:
        assert kwargs.get("key") == (KEY if url.startswith(mh.API) else None)
        assert KEY not in url and KEY not in str(kwargs.get("body"))
    assert seen[2][2]["body"] == (tmp_path / spec.filename).read_bytes()
    payload = json.loads(seen[3][2]["body"])
    assert payload["style"]["prompt"].endswith(mh.TEXT_FREE)
    assert payload["audio"] is False and payload["end_seconds"] == 4
    assert (payload["model"], payload["resolution"]) == ("ltx-2.5", "480p")
    assert payload["assets"] == {"image_file_path": UPLOAD["items"][0]["file_path"]}
    (jobs(tmp_path).folder / LEDGER_NAME).unlink()
    with pytest.raises(Problem, match="incomplete"):
        run(tmp_path, spec)


@pytest.mark.parametrize("asset", ["api-assets/../file.png", "https://private.invalid/x", "api-assets/a?sig=x"])
def test_untrusted_asset_blocks_paid_post(monkeypatch, tmp_path, spec, asset):
    seen = transport(monkeypatch, [{"credits": 150}, {"items": [{"file_path": asset, "upload_url": "unused"}]}])
    with pytest.raises(Problem, match="uncertain"):
        run(tmp_path, spec)
    assert len(seen) == 2 and jobs(tmp_path).receipt(a.identity(spec))["phase"] == "upload"


@pytest.mark.parametrize("credits", [True, 95, "200"])
def test_balance_checked_before_upload(monkeypatch, tmp_path, spec, credits):
    seen = transport(monkeypatch, [{"credits": credits}])
    with pytest.raises(Problem, match="credits|availability"):
        run(tmp_path, spec)
    assert len(seen) == 1 and not jobs(tmp_path).ledger.holds


def test_no_excess_coverage_and_invalid_seed_before_purchase(monkeypatch, tmp_path, spec):
    seen = transport(monkeypatch, [])
    write_pcm_wav(tmp_path / "01.wav", media.demo_audio())
    opts = dict(media_dir=tmp_path, output=tmp_path, voice_dir=tmp_path,
                allow_animation_credits=96, settings=CONF)
    with pytest.raises(Problem, match="four seconds"):
        engine.generate(brief(spec), **opts)
    (tmp_path / spec.filename).write_bytes(b"unapproved image bytes")
    with pytest.raises(Problem, match="seed"):
        engine.generate(brief(spec), **opts)
    assert not seen and not jobs(tmp_path).ledger.holds


def movie(path, *, moving=True):
    source = "testsrc2" if moving else "color=black"
    sep = "=" if moving else ":"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    f"{source}{sep}size=854x480:rate=24:duration=4", "-c:v", "libx264", "-preset", "ultrafast",
                    "-threads", "2", str(path)], check=True, timeout=30)
    return path.read_bytes()


def test_expired_download_recover_and_build_from_cli(monkeypatch, tmp_path, spec, capsys):
    path = tmp_path / "an example.json"
    path.write_text(brief(spec).model_dump_json())
    write_pcm_wav(tmp_path / "01.wav", media.demo_audio()[:3*media.RATE*2])
    video = movie(tmp_path / "local simulation.mp4")
    seen = create(monkeypatch, CREATED, DONE, TimeoutError(PRIVATE), DONE, video)
    monkeypatch.setattr(cli, "local_settings", lambda: {"MAGIC_HOUR_API_KEY": KEY})
    root = tmp_path / "private root"
    args = ["generate", str(path), "--voice-dir", str(tmp_path), "--output", str(root),
            "--allow-animation-credits", "96"]
    assert cli.main(["check", str(path), "--voice-dir", str(tmp_path)]) == 0
    assert not seen
    assert cli.main(args) == 1
    request = a.identity(spec)
    assert len(seen) == 6
    assert jobs(root).receipt(request)["state"] == "complete"
    assert not jobs(root).receipt(request)["media_validated"]
    # Accepted recovery is independent of both seed availability and speech keys.
    seed = tmp_path / spec.filename
    saved = seed.read_bytes()
    seed.unlink()
    assert cli.main(["animation-collect", request, "--output", str(root)]) == 0
    seed.write_bytes(saved)
    assert len(seen) == 8 and all(row[0] == "GET" for row in seen[4:])
    assert all("key" not in seen[k][2] for k in (2, 5, 7))
    assert cli.main(args) == 0
    folder, = root.glob("local-*")
    project = load_project(folder)
    assert project.status == "human_review_required" and not project.episode["publishing_enabled"]
    assert project.shots[0].asset_type == "concept_animation" and project.shots[0].duration_seconds == 4
    assert project.rights[0]["seed_sha256"] == spec.sha256
    receipt = project.episode["animation_requests"][request]
    assert receipt["credits_charged"] == 96 and receipt["source_dimensions"] == [854, 480]
    assert project.costs == {"magic_hour_credits": 96, "magic_hour_new_credits": 0,
                             "magic_hour_reused_credits": 96}
    assert receipt["submitted_this_build"] is False
    assert not receipt["approved_for_edit"] and receipt["media_validated"] and not receipt["native_1080p"]
    assert project.timeline["frames"] == 120 and project.qc["technical"]["technical_passed"]
    assert sha(folder / project.shots[0].asset_path) == receipt["sha256"]
    assert project.narration["kind"] == "supplied_audio" and not project.episode["provider_requests"]
    assert cli.main(args) == 0
    # Lost normalized asset: local verification and normalization, no API request.
    normalized = folder / project.shots[0].asset_path
    normalized.unlink()
    jobs(root).collect(request)
    assert normalized.is_file() and len(seen) == 8
    output = str(capsys.readouterr())
    assert "Reused" in output and KEY not in output and PRIVATE not in output
    assert "0 new; 96 historical credits reused" in output
    assert not any(KEY in p.read_text() or PRIVATE in p.read_text() for p in root.rglob("*.json"))
    assert not list(root.glob(".render-*"))


def test_static_download_keeps_raw_without_another_purchase(monkeypatch, tmp_path, spec):
    seen = create(monkeypatch, CREATED, DONE, movie(tmp_path / "static.mp4", moving=False))
    for _ in range(2):
        with pytest.raises(Problem, match="retained raw"):
            run(tmp_path, spec)
    assert len(seen) == 6
    row = jobs(tmp_path).receipt(a.identity(spec))
    assert row["raw_sha256"] == sha(tmp_path / "static.mp4")
    assert row["reserved_credits"] == 96 and not row["media_validated"]


@pytest.mark.parametrize("status", [302, 307, 400, 402, 429, 503])
def test_http_error_is_not_a_billing_verdict(monkeypatch, tmp_path, spec, status):
    # Exercise the actual guarded transport down to the TLS boundary.
    calls = []
    class Reply(io.BytesIO):
        def getheader(self, key, fallback=None):
            return fallback

    class FakeTLS:
        def __init__(self, host, address, timeout):
            self.host = host

        def request(self, method, path, *, body, headers):
            calls.append((method, self.host, path, headers))
            if self.host == "api.magichour.ai":
                assert headers["Authorization"] == "Bearer " + KEY
            else:
                assert self.host == "media.invalid" and "Authorization" not in headers

        def getresponse(self):
            data = [{"credits": 200}, UPLOAD, {}, {"message": PRIVATE, "credits_charged": 0}]
            reply = Reply(json.dumps(data[len(calls)-1]).encode())
            reply.status = 200 if len(calls) < 4 else status
            return reply

        def close(self):
            pass

    monkeypatch.setattr(mh, "_resolve_public", lambda _: ())
    monkeypatch.setattr(mh, "_PinnedHTTPSConnection", FakeTLS)
    for _ in range(2):
        with pytest.raises(Problem) as exc:
            run(tmp_path, spec)
        assert PRIVATE not in str(exc.value)
    row = jobs(tmp_path).receipt(a.identity(spec))
    assert row["state"] == "unknown" and row["reserved_credits"] == 96 and row["credits_charged"] is None
    assert len(calls) == 4 and calls[-1][2] == "/v1/image-to-video"


@pytest.mark.parametrize("url", ["http://media.invalid/u", "https://127.0.0.1/u",
                                  "https://admin@media.invalid/u", "https://media.invalid:444/u"])
def test_signed_media_is_anonymous_and_public_only(url):
    with pytest.raises(Problem):
        mh.MagicHour(KEY).download({"downloads": [{"url": url}]})


def test_no_dns_rebinding_to_private_address(monkeypatch):
    monkeypatch.setattr(mh.socket, "getaddrinfo", lambda *args, **kw: [
        (mh.socket.AF_INET, mh.socket.SOCK_STREAM, mh.socket.IPPROTO_TCP, "", ("10.0.0.1", 443))])
    with pytest.raises(Problem):
        mh.MagicHour(KEY).download({"downloads": [{"url": "https://media.invalid/" + PRIVATE}]})


def test_deduplicate_inputs_and_preflight_whole_batch(monkeypatch, spec, tmp_path):
    seen = transport(monkeypatch, [])
    other = spec.model_copy(update={"action": "The water drains away."})
    assert a.identity(spec) != a.identity(other)
    assert a.identity(spec.model_copy(update={"filename": "copy.png"})) == a.identity(spec)
    with pytest.raises(Problem, match="192"):
        jobs(tmp_path).finish({1: spec, 2: other}, tmp_path, 96, {})
    assert not seen


def test_ledger_edit_never_erases_a_hold(tmp_path, spec, monkeypatch):
    seen = create(monkeypatch, TimeoutError())
    with pytest.raises(Problem):
        run(tmp_path, spec)
    record = jobs(tmp_path).folder / LEDGER_NAME
    changes = json.loads(record.read_bytes())
    changes["holds"][a.identity(spec)]["reserved_credits"] = 0
    record.write_text(json.dumps(changes))
    with pytest.raises(Problem, match="incomplete"):
        run(tmp_path, spec)
    assert len(seen) == 4


def test_separate_clients_and_no_key_on_signed_transfer(tmp_path, spec, monkeypatch):
    observed = []
    def fake(method, url, **kwargs):
        observed.append((url, kwargs.get("key")))
        if url == mh.API + "files/upload-urls":
            return json.dumps(UPLOAD).encode()
        return b'{"credits":200}'

    monkeypatch.setattr(mh, "_transfer", fake)
    first, second = mh.MagicHour(KEY), mh.MagicHour(OTHER)
    first.balance()
    second.balance()
    first.upload(b"local bytes", "png")
    second.poll("job")
    first.balance()
    assert [key for _, key in observed] == [KEY, OTHER, KEY, None, OTHER, KEY]
    assert all(KEY not in url and OTHER not in url for url, _ in observed)


def test_wrong_duration_from_python_copy_does_not_even_request_upload_url(tmp_path, spec, monkeypatch):
    seen = transport(monkeypatch, [])
    with pytest.raises(ValidationError):
        run(tmp_path, spec.model_copy(update={"seconds": 3}))
    assert not seen


def test_explicit_seed_upload_consent_and_exclusive_media(tmp_path, spec):
    with pytest.raises(ValidationError):
        Animation.model_validate(dict(spec.model_dump(), approved_for_upload=False))
    data = brief(spec).model_dump()
    data["notes"][0]["clip"] = {"filename": "also.mp4", "rights": "owned", "sha256": "b"*64,
                                "attribution": "fixture"}
    with pytest.raises(ValidationError):
        Brief.model_validate(data)


@pytest.mark.parametrize("revised", [0, 95, 110])
def test_expired_download_conflicting_settlement_freezes_root(monkeypatch, tmp_path, spec, revised):
    seen = create(monkeypatch, CREATED, DONE, TimeoutError(PRIVATE), dict(DONE, credits_charged=revised),
                  TimeoutError(PRIVATE))
    with pytest.raises(Problem):
        run(tmp_path, spec)
    request = a.identity(spec)
    with pytest.raises(Problem, match="conflict"):
        jobs(tmp_path).collect(request)
    recovered = jobs(tmp_path)
    row = recovered.receipt(request)
    assert row["credits_charged"] == 96 and row["reserved_credits"] == max(96, revised)
    assert row["settlement_conflict"] and recovered.ledger.data["frozen"]
    with pytest.raises(Problem, match="conflict"):
        recovered.collect(request)
    with pytest.raises(Problem, match="frozen"):
        run(tmp_path, spec.model_copy(update={"action": "The water drains away."}), 5000)
    assert len(seen) == 7 and seen[-1][0] == "GET"


@pytest.mark.parametrize("history", ["v2-manifest", "v3-anchor", "incomplete-restore"])
def test_lost_animation_history_never_starts_fresh(monkeypatch, tmp_path, spec, history):
    seen = create(monkeypatch, TimeoutError())
    with pytest.raises(Problem):
        run(tmp_path, spec)
    request = a.identity(spec)
    root = tmp_path / "restored" if history != "v3-anchor" else tmp_path
    if history == "v3-anchor":
        (root / "animation-receipts").rename(root / "moved-aside")
    else:
        root.mkdir()
        if history == "incomplete-restore":
            jobs(root)
        folder = root / "local-001"
        folder.mkdir()
        (folder / "episode_project.json").write_text(json.dumps({
            "episode": {"animation_requests": {request: {"request": request, "credits_charged": 96}}},
            "costs": {"magic_hour_credits": 0}}))
    with pytest.raises(Problem, match="incomplete|restore|history"):
        jobs(root)
    if history != "incomplete-restore":
        assert not (root / "animation-receipts" / LEDGER_NAME).exists()
    assert len(seen) == 4


@pytest.mark.parametrize("field", ["gemini_key", "openrouter_key", "magic_hour_key"])
def test_no_configured_key_can_be_recorded_as_project_id(monkeypatch, tmp_path, spec, field):
    settings = Settings(gemini_key="synthetic-google-" + "a"*16,
                        openrouter_key="synthetic-router-" + "b"*16, magic_hour_key=KEY)
    injected = getattr(settings, field)
    seen = create(monkeypatch, {"id": "id-" + injected})
    with pytest.raises(Problem, match="uncertain"):
        jobs(tmp_path, settings).finish({1: spec}, tmp_path, 96, {})
    current = jobs(tmp_path, settings)
    request = a.identity(spec)
    with pytest.raises(Problem) as error:
        current.resolve(request, "e"*64, project_id=injected)
    assert current.receipt(request)["state"] == "unknown"
    assert injected not in str(error.value)
    assert all(injected not in f.read_text() for f in current.folder.iterdir())
    assert len(seen) == 4


# Only synthetic prefixes; no real token material is used.
SHAPES = {"gemini_key": "AIza" + "g"*22, "openrouter_key": "sk-or-v1-" + "r"*22,
          "magic_hour_key": "mhk_live_" + "m"*22}


@pytest.mark.parametrize("foreign,target", [(source, dest) for source in SHAPES for dest in SHAPES if source != dest])
def test_foreign_keys_rejected_even_in_inactive_fields(monkeypatch, tmp_path, foreign, target):
    # Keep fields distinct so rejection cannot rely on duplicate-value detection.
    values = dict(SHAPES, **{target: SHAPES[foreign]+"wrong"})
    config = Settings(**values)
    seen = transport(monkeypatch, [])
    for validate in (lambda: config.validate(False), lambda: config.validate(True),
                     lambda: jobs(tmp_path, config)):
        with pytest.raises(Problem) as error:
            validate()
        assert not any(v in str(error.value) for v in values.values())
    assert not seen and not list(tmp_path.iterdir())


@pytest.mark.parametrize("field", ["tts", "voice", "writer", "reviewer"])
def test_credential_shapes_in_public_options_also_block_animation(monkeypatch, tmp_path, field):
    seen = transport(monkeypatch, [])
    config = Settings(**SHAPES, **{field: "vendor/mhk_test_" + "z"*22})
    with pytest.raises(Problem):
        jobs(tmp_path, config)
    assert not seen


def test_opaque_keys_supported_but_refuse_duplicate_or_known_foreign_tokens():
    Settings(**SHAPES).validate(True)
    Settings(**SHAPES).validate_animation()
    for foreign in [SHAPES["gemini_key"], SHAPES["openrouter_key"], "sk-proj-" + "o"*22]:
        with pytest.raises(Problem):
            mh.MagicHour(foreign)
    with pytest.raises(Problem):
        Settings(gemini_key=OTHER, openrouter_key=KEY, magic_hour_key=OTHER).validate(False)
    for prefix in ("sk-ant-", "ghp_", "xai-", "gsk_", "hf_"):
        with pytest.raises(Problem):
            Settings(gemini_key=OTHER, openrouter_key=prefix + "o"*22).validate(True)


def test_cli_reconciliation_never_persists_other_credentials(monkeypatch, tmp_path, spec, capsys):
    # A generic alphanumeric key could also pass a provider-ID or evidence-hash regex.
    other_key = "e"*64
    seen = create(monkeypatch, TimeoutError())
    with pytest.raises(Problem):
        run(tmp_path, spec)
    monkeypatch.setattr(cli, "local_settings", lambda: {"MAGIC_HOUR_API_KEY": KEY, "GEMINI_API_KEY": other_key})
    args = ["animation-resolve", a.identity(spec), "--output", str(tmp_path), "--project-id"]
    for candidate, proof in [(other_key, "b"*64), ("safe-id", other_key), (SHAPES["openrouter_key"], "b"*64)]:
        assert cli.main([*args, candidate, "--evidence-sha256", proof]) == 1
    assert jobs(tmp_path).receipt(a.identity(spec))["state"] == "unknown"
    output = str(capsys.readouterr()) + "".join(f.read_text() for f in jobs(tmp_path).folder.iterdir())
    assert all(v not in output for v in (other_key, KEY, SHAPES["openrouter_key"]))
    assert len(seen) == 4


def stub_media(monkeypatch, tmp_path):
    # The CLI integration test covers real FFmpeg. These isolate purchase events.
    def normalize(raw, prepared):
        prepared.write_bytes(raw.read_bytes())
        return {}

    def render(brief, clips, rows, pcm, folder, **kwargs):
        for name in engine.ARTIFACTS.values():
            (folder / name).write_bytes(b"checked fixture")
        report = {"technical_passed": True, "video_sha256": sha(folder / "preview.mp4")}
        return dict(report, report_hash=engine.canonical_hash(report))

    monkeypatch.setattr(a, "normalize_animation", normalize)
    monkeypatch.setattr(engine, "assemble", render)
    monkeypatch.setattr(engine, "check_runtime", lambda **kw: [])
    pcm = media.demo_audio()[:3*media.RATE*2]
    for i in range(1, 4):
        write_pcm_wav(tmp_path / f"{i:02}.wav", pcm)
    return dict(media_dir=tmp_path, voice_dir=tmp_path, output=tmp_path / "private output",
                settings=CONF, allow_animation_credits=192)


def test_distinct_costs_reuse_and_exact_cache(monkeypatch, tmp_path, spec):
    opts = stub_media(monkeypatch, tmp_path)
    seen = create(monkeypatch, CREATED, dict(DONE, credits_charged=82), b"first",
                  {"credits": 400}, UPLOAD, b"", {"id": "other"}, dict(DONE, id="other", credits_charged=91), b"next")
    first = engine.generate(brief(spec), **opts)
    assert load_project(first.folder).costs["magic_hour_credits"] == 82
    assert (first.new_animation_credits, first.reused_animation_credits) == (82, 0)
    other = spec.model_copy(update={"action": "A floating boat drifts down the canal."})
    data = brief(spec).model_dump()
    data["notes"] += [data["notes"][0], brief(other).model_dump()["notes"][0]]
    combined = Brief.model_validate(data)
    second = engine.generate(combined, **opts)
    project = load_project(second.folder)
    assert len(project.episode["animation_requests"]) == 2
    assert project.costs == {"magic_hour_credits": 173, "magic_hour_new_credits": 91,
                             "magic_hour_reused_credits": 82}
    assert (second.animation_submissions, second.new_animation_credits, second.reused_animation_credits) == (1, 91, 82)
    cached = engine.generate(combined, **opts)
    assert cached.reused_video
    assert (cached.animation_submissions, cached.new_animation_credits, cached.reused_animation_credits) == (0, 0, 173)
    assert load_project(cached.folder).costs == project.costs
    assert len(seen) == 12


def test_concurrent_identical_purchase_is_locked_then_reused(monkeypatch, tmp_path, spec):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    opts = stub_media(monkeypatch, tmp_path)
    seen = create(monkeypatch, CREATED, DONE, b"synthetic bytes")
    entered, release = threading.Event(), threading.Event()
    original = mh.MagicHour.create

    def pause(self, *args):
        entered.set()
        assert release.wait(8)
        return original(self, *args)

    monkeypatch.setattr(mh.MagicHour, "create", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(engine.generate, brief(spec), **opts)
        try:
            assert entered.wait(8)
            with pytest.raises(Problem, match="busy"):
                engine.generate(brief(spec), **opts)
        finally:
            release.set()
        assert first.result(timeout=8).animation_submissions == 1
    assert engine.generate(brief(spec), **opts).reused_video
    assert [s[0] for s in seen] == ["GET", "POST", "PUT", "POST", "GET", "GET"]


@pytest.mark.parametrize("name", ["preview.mp4", "poster.png", "soundtrack.wav", "episode_project.json"])
def test_resume_interrupted_final_promotion_without_repurchase_or_rerender(monkeypatch, tmp_path, spec, name):
    opts = stub_media(monkeypatch, tmp_path)
    seen = create(monkeypatch, CREATED, DONE, b"synthetic bytes")
    replace = Path.replace

    def interrupt(path, target):
        result = replace(path, target)
        if path.name == name and target.parent.name.startswith("local-"):
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "replace", interrupt)
        with pytest.raises(KeyboardInterrupt):
            engine.generate(brief(spec), **opts)
    folder, = opts["output"].glob("local-*")
    pending = folder / ".promoting"
    assert pending.is_dir()
    assert (folder / "episode_project.json").exists() == (name == "episode_project.json")
    monkeypatch.setattr(engine, "assemble", lambda *_a, **_kw: pytest.fail("unnecessary re-encode"))
    recovered = engine.generate(brief(spec), **opts)
    assert recovered.reused_video and not pending.exists()
    assert recovered.new_animation_credits == 0 and recovered.reused_animation_credits == 96
    project = load_project(folder)
    assert all(sha(folder / file) == digest for file, digest in project.episode["output_hashes"].items())
    assert len(seen) == 6


def test_partial_promotion_with_corrupt_output_stops_before_more_work(monkeypatch, tmp_path, spec):
    opts = stub_media(monkeypatch, tmp_path)
    seen = create(monkeypatch, CREATED, DONE, b"synthetic bytes")
    replace = Path.replace

    def interrupt(path, target):
        if path.name == "poster.png":
            raise OSError(PRIVATE)
        return replace(path, target)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "replace", interrupt)
        with pytest.raises(Problem, match="promotion") as error:
            engine.generate(brief(spec), **opts)
    assert PRIVATE not in str(error.value)
    folder, = opts["output"].glob("local-*")
    (folder / "preview.mp4").write_bytes(b"damaged")
    with pytest.raises(Problem, match="promotion"):
        engine.generate(brief(spec), **opts)
    assert not (folder / "episode_project.json").exists()
    assert len(seen) == 6


def test_documented_sound_example_and_timing_are_checked_offline(monkeypatch, tmp_path, spec, capsys):
    guide = (ROOT / "docs/ANIMATION.md").read_text(encoding="utf-8")
    example = json.loads(guide.split("```json", 1)[1].split("```", 1)[0])
    assert example["filename"] == "waves.png"
    (tmp_path / spec.filename).rename(tmp_path / example["filename"])
    example["sha256"] = spec.sha256
    data = json.loads((ROOT / "examples/starter/scripted.json").read_text(encoding="utf-8"))
    note = data["notes"][0]
    note["animation"] = example
    note["script"]["narration"] = "Which of these two tones reaches the listener first?"
    assert note["script"]["narration"] in " ".join(guide.split())
    path = tmp_path / "scripted.json"
    path.write_text(json.dumps(data))
    pcm = media.demo_audio()
    for take in ("02.wav", "03.wav"):
        write_pcm_wav(tmp_path / take, pcm)
    seen = transport(monkeypatch, [])
    monkeypatch.setattr(cli, "local_settings", lambda: {"MAGIC_HOUR_API_KEY": KEY})
    monkeypatch.setattr(cli, "check_runtime", lambda **kw: [])
    assert cli.main(["generate", str(path)]) == 0
    assert "96 credits estimated" in capsys.readouterr().out
    for ms, code in [(2499, 1), (2500, 0), (3720, 0), (3721, 1)]:
        write_pcm_wav(tmp_path / "01.wav", pcm[:ms*48])
        assert cli.main(["check", str(path), "--voice-dir", str(tmp_path)]) == code
    assert not seen and not (tmp_path / "animation-receipts").exists()


def test_old_zero_cost_manifest_reuses_receipts_not_misstated_total(monkeypatch, tmp_path, spec):
    opts = stub_media(monkeypatch, tmp_path)
    root = opts["output"]
    root.mkdir()
    seen = create(monkeypatch, CREATED, DONE, b"fixture")
    original = engine.generate(brief(spec), **opts)
    legacy = original.folder.rename(root / "local-old-format")
    project = load_project(legacy)
    project.costs = {"magic_hour_credits": 0}
    request = a.identity(spec)
    receipt = project.episode["animation_requests"][request]
    receipt.pop("submitted_this_build")
    receipt.pop("settlement_conflict")
    engine.save_project(project, legacy)
    before = sha(legacy / "episode_project.json")
    result = engine.generate(brief(spec), **opts)
    assert sha(legacy / "episode_project.json") == before
    assert result.reused_animation_credits == 96 and result.new_animation_credits == 0
    assert (root / ".animation-history.json").is_file()
    current = load_project(result.folder)
    assert current.costs["magic_hour_credits"] == 96
    current.costs["magic_hour_credits"] = 0
    engine.save_project(current, result.folder)
    with pytest.raises(Problem, match="accounting"):
        engine.generate(brief(spec), **opts)
    assert len(seen) == 6


def test_missing_charge_at_refresh_never_releases_hold(monkeypatch, tmp_path, spec):
    seen = create(monkeypatch, CREATED, DONE, TimeoutError(), {"status": "complete"}, DONE, TimeoutError())
    for _ in range(2):
        with pytest.raises(Problem):
            run(tmp_path, spec)
    request = a.identity(spec)
    saved = jobs(tmp_path).receipt(request)
    assert saved["accounting_uncertain"] and saved["reserved_credits"] == saved["credits_charged"] == 96
    with pytest.raises(Problem, match="charge"):
        run(tmp_path, spec.model_copy(update={"action": "The boat drops back down."}), 5000)
    with pytest.raises(Problem, match="download"):
        jobs(tmp_path).collect(request)
    assert not jobs(tmp_path).receipt(request)["accounting_uncertain"]
    assert [item[0] for item in seen[4:]] == ["GET"]*5


@pytest.mark.parametrize("later", ["error", "processing", "unexpected"])
def test_status_change_cannot_hide_higher_charge(monkeypatch, tmp_path, spec, later):
    seen = create(monkeypatch, CREATED, DONE, TimeoutError(PRIVATE),
                  {"id": CREATED["id"], "status": later, "credits_charged": 150})
    request = a.identity(spec)
    with pytest.raises(Problem, match="download"):
        run(tmp_path, spec)
    with pytest.raises(Problem):
        jobs(tmp_path).collect(request)
    current = jobs(tmp_path)
    row = current.receipt(request)
    assert row["state"] == "complete" and row["credits_charged"] == 96
    assert row["reserved_credits"] == 150 and current.ledger.data["frozen"]
    assert row["settlement_conflict"]
    with pytest.raises(Problem, match="frozen"):
        run(tmp_path, spec.model_copy(update={"action": "Now the boat drifts to the left."}), 10000)
    assert len(seen) == 7 and seen[-1][0] == "GET"


@pytest.mark.parametrize("field", ["script", "shot", "rights", "claims", "source"])
def test_manifest_metadata_changes_rejected_then_restored(monkeypatch, tmp_path, spec, field):
    opts = stub_media(monkeypatch, tmp_path)
    seen = create(monkeypatch, CREATED, DONE, b"synthetic bytes")
    original = engine.generate(brief(spec), **opts)
    path = original.folder / "episode_project.json"
    pristine = path.read_bytes()
    data = json.loads(pristine)
    if field == "script":
        data["script"]["beats"][0]["narration"] = "This line did not belong to the saved project."
    elif field == "shot":
        data["shots"][0]["semantic_target"] = "Unrelated subject"
    elif field == "rights":
        data["rights"][0]["attribution"] = "Incorrect owner"
    elif field == "claims":
        data["claims"][0]["text"] = "Unsupported assertion."
    else:
        data["sources"][0]["text"] = "Changed citation."
    path.write_text(json.dumps(data))
    with pytest.raises(Problem, match="integrity|manifest"):
        engine.generate(brief(spec), **opts)
    path.write_bytes(pristine)
    assert engine.generate(brief(spec), **opts).reused_video and len(seen) == 6


@pytest.mark.parametrize("status,reported", [("error", 0), ("canceled", 11), ("cancelled", 150)])
def test_unconfirmed_refund_or_cancellation_is_not_a_final_charge(monkeypatch, tmp_path, spec, status, reported):
    seen = create(monkeypatch, CREATED, {"status": status, "credits_charged": reported})
    with pytest.raises(Problem, match="rejected"):
        run(tmp_path, spec)
    req = a.identity(spec)
    current = jobs(tmp_path)
    row = current.receipt(req)
    assert row["project_id"] == CREATED["id"]
    assert row["reserved_credits"] == max(96, reported) and not row["settled"]
    assert row["accounting_uncertain"]
    with pytest.raises(Problem):
        current.plan({1: spec.model_copy(update={"action": "A different wave."})}, 1000)
    current.resolve(req, "f" * 64, rejected_credits=3)
    final = jobs(tmp_path).receipt(req)
    assert final["project_id"] == CREATED["id"] and final["settled"]
    assert final["reserved_credits"] == 3 and not final["accounting_uncertain"]
    with pytest.raises(Problem):
        current.resolve(req, "a" * 64, rejected_credits=0)
    assert len(seen) == 5


def test_new_unrecognized_status_still_records_larger_exposure(monkeypatch, tmp_path, spec):
    seen = create(monkeypatch, CREATED, {"status": "other", "credits_charged": 154})
    with pytest.raises(Problem, match="Unrecognized"):
        run(tmp_path, spec)
    current = jobs(tmp_path)
    row = current.receipt(a.identity(spec))
    assert row["project_id"] == CREATED["id"]
    assert row["reserved_credits"] == 154 and current.ledger.data["frozen"]
    assert len(seen) == 5


@pytest.mark.parametrize("missing", [True, False])
def test_zero_or_wrong_identity_is_not_proof_of_completion(monkeypatch, tmp_path, spec, missing):
    response = {"status": "complete", "credits_charged": 0}
    if not missing:
        response["id"] = "different-project"
    seen = create(monkeypatch, CREATED, response)
    with pytest.raises(Problem):
        run(tmp_path, spec)
    row = jobs(tmp_path).receipt(a.identity(spec))
    assert row["state"] == "accepted" and not row["settled"] and row["reserved_credits"] == 96
    assert row["project_id"] == CREATED["id"] and len(seen) == 5
