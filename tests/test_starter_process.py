"""Process-level purchase/restart tests; no network, real users or provider keys."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest
from PIL import Image

from pipeline.composition_quality import sha
from pipeline.gemini_tts import write_pcm_wav
from pipeline.starter import media
from pipeline.starter.setup import ROOT

CHILD = r"""
from pathlib import Path
import json, os, sys, time
sys.path.insert(0, str(Path.cwd()))
def offline(event,args):
    if event in {"socket.connect","socket.getaddrinfo","socket.sendto","subprocess.Popen"}:
        raise AssertionError("no external calls in purchase test")
sys.addaudithook(offline)
base, folder, cmd, action, cap = sys.argv[1:]
base = Path(base)
Path.home = classmethod(lambda cls: base / "fake user")
from pipeline.starter import engine, animations, magic_hour, setup
from pipeline.starter.brief import Brief
from pipeline.composition_quality import sha
from pipeline.project_store import canonical_hash
key = "fixture-only-credential-" + "z"*16
settings = setup.Settings(magic_hour_key=key if cmd!="rotated" else key+"other")
def post(method,url,**kwargs):
    if url.endswith("/account"):
        return b'{"credits":9000}'
    if url.endswith("/files/upload-urls"):
        return b'{"items":[{"file_path":"api-assets/test.png","upload_url":"https://media.invalid/upload"}]}'
    if method=="PUT":
        return b""
    if url.endswith("/image-to-video"):
        with (base/"events").open("ab") as handle:
            handle.write(b"POST\n")
            handle.flush()
            os.fsync(handle.fileno())
        if cmd=="pause":
            time.sleep(18)
        return b'{"id":"fake-generated","credits_charged":96}'
    if "/video-projects/" in url:
        if cmd == "unexpected":
            return b'{"id":"fake-generated","status":"unfamiliar","credits_charged":150}'
        if cmd in {"error","canceled","cancelled"}:
            return json.dumps({"status":cmd, "credits_charged":0}).encode()
        return b'{"id":"fake-generated","status":"complete","credits_charged":96,"downloads":[{"url":"https://media.invalid/clip"}]}'
    if url=="https://media.invalid/clip":
        return b"fixture"
    raise AssertionError("unexpected transport")
def normalize(raw,path):
    path.write_bytes(raw.read_bytes())
    return {}
def assemble(brief, clips, rows, pcm, stage, **kw):
    for name in engine.ARTIFACTS.values():
        (stage / name).write_bytes(b"test")
    record = {"technical_passed":True,"video_sha256":sha(stage/"preview.mp4")}
    return dict(record, report_hash=canonical_hash(record))
engine.check_runtime = lambda **kw: []
engine.assemble = assemble
animations.normalize_animation = normalize
magic_hour._transfer = post
if cmd.startswith("interrupt:"):
    _, cmd, target, occurrence = cmd.split(":")
    replace = os.replace
    def cut_after_commit(src, dst):
        global occurrence
        replace(src, dst)
        if cmd == "after-post" and not (base / "events").exists():
            return
        if Path(dst).name == target:
            occurrence = int(occurrence) - 1
            if occurrence == 0:
                os._exit(73)
    os.replace = cut_after_commit
spec = json.loads((base/"brief.json").read_text())
spec["notes"][0]["animation"]["action"] = action
brief = Brief.model_validate(spec)
try:
    if cmd == "as-v4":
        from pipeline.starter import credential_scope as scope
        index = scope._store(key) / "inventory.json"
        original = scope._verified(index, key)
        original.pop("generation")
        scope._signed_save(index, key, original)
        scope._signed_save(index.with_name("identity.json"), key, original["id"])
        print("legacy inventory")
        sys.exit(0)
    if cmd == "enroll":
        animations.enroll(settings, new=True)
        print("enrolled")
        sys.exit(0)
    if cmd.startswith("legacy-"):
        root = base/folder
        root.mkdir()
        target = root/"animation-receipts"
        ledger = animations._open(target, key)
        request = animations.identity(brief.notes[0].animation)
        attempt = {"state":"rejected" if cmd=="legacy-failed" else "complete","project_id":cmd[7:],"phase":"generation",
                   "seed_sha256":brief.notes[0].animation.sha256,"media_validated":False}
        ledger.reserve(request,96,1000,request+".json",attempt=attempt)
        ledger.reconcile(request,int(cap),terminal=True)
        animations._remember(target,ledger)
        print("legacy")
        sys.exit(0)
    if cmd=="migrate":
        print("imported", animations.enroll(settings,[base/name for name in folder.split(",")]))
        sys.exit(0)
    if cmd == "inspect":
        jobs = animations.Jobs(base/folder, settings)
        row = jobs.receipt(next(iter(jobs.ledger.holds)))
        print(row["project_id"], row["state"], row["reserved_credits"], row["settled"])
        sys.exit(0)
    result = engine.generate(brief, media_dir=base, voice_dir=base, settings=settings,
                             output=base/folder, allow_animation_credits=int(cap))
    print("reused" if result.reused_video else "rendered")
except setup.Problem as exc:
    print("blocked:", str(exc))
"""


@pytest.fixture
def unregistered(tmp_path):
    path = tmp_path / "with spaces"
    path.mkdir()
    (path / "fake user").mkdir()
    seed = path / "seed.png"
    Image.new("RGB", (1280, 720), "#345678").save(seed)
    spec = json.loads((ROOT / "examples/starter/scripted.json").read_text())
    spec["notes"] = spec["notes"][:1]
    spec["notes"][0]["script"]["narration"] = "Which tone reaches the other side first?"
    spec["notes"][0]["animation"] = dict(
        profile="ltx_480p_test_v1", seconds=4, filename=seed.name, sha256=sha(seed),
        rights="owned", attribution="Own drawing", approved_for_upload=True,
        action="Two waves move together.", purpose="Compare the speed.")
    (path / "brief.json").write_text(json.dumps(spec))
    write_pcm_wav(path / "01.wav", media.demo_audio()[:3*media.RATE*2])
    return path


@pytest.fixture
def work(unregistered):
    assert run(unregistered, "first", "enroll") == "enrolled"
    return unregistered


def command(work, folder, mode="run", action="Two waves move together.", cap=96):
    return [sys.executable, "-I", "-B", "-c", CHILD, str(work), folder, mode, action, str(cap)]


def run(*args, **kw):
    result = subprocess.run(command(*args, **kw), cwd=ROOT, capture_output=True, text=True, timeout=12)
    assert result.returncode == 0, result.stderr[-500:]
    return result.stdout.strip()


def count(work):
    return len((work / "events").read_bytes().splitlines()) if (work / "events").exists() else 0


@pytest.mark.parametrize("second", ["first", "second"])
def test_process_kill_does_not_release_uncertain_attempt(work, second):
    child = subprocess.Popen(command(work, "first", "pause"), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 8
        while not count(work) and time.monotonic() < deadline and child.poll() is None:
            time.sleep(.025)
        assert count(work) == 1
        during = run(work, second)
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=4)
    after = run(work, second)
    changed = run(work, second, action="The higher wave shrinks.", cap=9999)
    assert count(work) == 1
    assert all(result.startswith("blocked") for result in (during, after, changed))


def test_two_roots_never_buy_the_same_motion_twice(work):
    assert run(work, "first") == "rendered"
    assert run(work, "first") == "reused"
    other = run(work, "second", cap=9999)
    assert count(work) == 1
    assert other.startswith("blocked")


@pytest.mark.parametrize("other,expected", [("projectA", 96), ("projectB", 192)])
def test_v3_inventory_counts_purchases_not_prompts(unregistered, other, expected):
    base = unregistered
    assert run(base, "one", "legacy-projectA") == "legacy"
    assert run(base, "two", "legacy-" + other) == "legacy"
    assert run(base, "one,two", "migrate") == f"imported {expected}"
    assert run(base, "three", cap=9000).startswith("blocked")  # identical request
    action = "Change the second wave smoothly."
    assert run(base, "three", action=action, cap=expected+95).startswith("blocked")
    assert count(base) == 0
    assert run(base, "three", action=action, cap=expected+96) == "rendered"
    assert count(base) == 1


@pytest.mark.parametrize("bad", ["missing", "wrong-charge", "wrong-request", "no-witness", "no-ledger"])
def test_v3_invalid_inventory_never_partially_enrolls(unregistered, bad):
    base = unregistered
    assert run(base, "one", "legacy-id") == "legacy"
    if bad != "missing":
        kw = {"cap": 17} if bad == "wrong-charge" else {}
        if bad == "wrong-request":
            kw["action"] = "A different prompt for the same project."
        assert run(base, "two", "legacy-id", **kw) == "legacy"
    if bad == "no-witness":
        (base / "two/.animation-history.json").unlink()
    if bad == "no-ledger":
        (base / "two/animation-receipts/.animation-credits.ledger").unlink()
    assert run(base, "one,two", "migrate").startswith("blocked")
    assert not (base / "one/.animation-scope.json").exists()
    assert run(base, "three").startswith("blocked")
    assert not list((base / "fake user").rglob("inventory.json"))
    assert count(base) == 0


@pytest.mark.parametrize("lost", ["anchor", "history", "ledger", "registrar", "identity", "rotated", "edited"])
def test_missing_or_changed_scope_is_not_regenerated(work, lost):
    assert run(work, "one") == "rendered"
    index, = (work / "fake user").rglob("inventory.json")
    files = {"anchor": work / "one/.animation-scope.json", "history": work / "one/.animation-history.json",
             "ledger": work / "one/animation-receipts/.animation-credits.ledger",
             "registrar": index, "identity": index.with_name("identity.json")}
    if lost in files:
        files[lost].unlink()
    if lost == "edited":
        data = json.loads(index.read_bytes())
        data["record"]["roots"].clear()
        index.write_text(json.dumps(data))
    action = "Show the wave height falling."
    assert run(work, "two", "rotated" if lost == "rotated" else "run", action, 9999).startswith("blocked")
    assert count(work) == 1
    if lost in files:
        assert not files[lost].exists()
    assert not (work / "two/animation-receipts").exists()
    for state in (work / "fake user").rglob("*.json"):
        assert b"fixture-only-credential" not in state.read_bytes()


def test_process_stale_private_ledger_snapshot_is_rejected(work):
    # A rejected operation enrolls an empty, identified root before any spend.
    assert run(work, "one", cap=95).startswith("blocked")
    ledger = work / "one/animation-receipts/.animation-credits.ledger"
    history = work / "one/.animation-history.json"
    old = (ledger.read_bytes(), history.read_bytes())
    assert run(work, "one") == "rendered"
    # Simulate an incomplete restore with none of the receipt/media/manifest evidence.
    root = work / "one"
    (root / "animation-receipts").rename(work / "archive")
    (root / "animation-receipts").mkdir()
    (work / "archive/owner.json").replace(root / "animation-receipts/owner.json")
    ledger.write_bytes(old[0])
    history.write_bytes(old[1])
    next(root.glob("local-*")).rename(work / "archive-draft")
    assert run(work, "two").startswith("blocked")
    assert count(work) == 1


@pytest.mark.parametrize("failure", ["error", "canceled", "cancelled"])
@pytest.mark.parametrize("earlier", ["", "unexpected"])
def test_zero_does_not_release_accepted_attempt_across_processes(work, failure, earlier):
    if earlier:
        assert "Unrecognized" in run(work, "first", earlier)
        assert run(work, "first", "inspect") == "fake-generated accepted 150 False"
    assert "rejected" in run(work, "first", failure)
    expected = 150 if earlier else 96
    assert run(work, "first", "inspect") == f"fake-generated rejected {expected} False"
    for name in ["first", "second"]:
        assert run(work, name, action="A second unique movement.", cap=2000).startswith("blocked")
    assert count(work) == 1


def test_v3_provisional_error_is_not_imported_as_free(unregistered):
    base = unregistered
    assert run(base, "one", "legacy-failed", cap=0) == "legacy"
    assert run(base, "one", "migrate") == "imported 96"
    assert run(base, "one", "inspect") == "failed rejected 96 False"
    assert run(base, "two", action="A new motion.", cap=1000).startswith("blocked")
    assert count(base) == 0


def interrupt(base, folder, operation, filename, occurrence=1):
    cmd = command(base, folder, f"interrupt:{operation}:{filename}:{occurrence}")
    child = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=12)
    assert child.returncode == 73, "expected a forced exit at a durable write"


@pytest.mark.parametrize("which", ["inventory.json", "identity.json"])
def test_older_valid_index_or_witness_blocks_another_root(work, which):
    path, = (work / "fake user").rglob(which)
    before = path.read_bytes()
    assert run(work, "first") == "rendered"
    current = path.read_bytes()
    path.write_bytes(before)
    duplicate = run(work, "second")
    different = run(work, "second", action="A different wave.", cap=999)
    assert count(work) == 1
    assert duplicate.startswith("blocked") and different.startswith("blocked")
    assert not (work / "second/animation-receipts").exists()
    assert path.read_bytes() == before
    assert run(work, "first", "migrate").startswith("blocked")
    assert run(work, "unused", "enroll").startswith("blocked")
    path.write_bytes(current)
    assert run(work, "first") == "reused"
    assert run(work, "second", cap=999).startswith("blocked")
    assert count(work) == 1


def test_rollback_dropping_only_one_of_several_roots(work):
    assert run(work, "first", cap=95).startswith("blocked")
    index, = (work / "fake user").rglob("inventory.json")
    one = index.read_bytes()
    assert run(work, "second") == "rendered"
    index.write_bytes(one)
    assert run(work, "first").startswith("blocked")
    assert count(work) == 1


@pytest.mark.parametrize(("target", "nth"), [
    ("identity.json", 1), (".animation-credits.ledger", 1), (".animation-scope.json", 1),
    (".animation-credits.ledger", 2), (".animation-scope.json", 2), ("inventory.json", 1),
])
def test_interrupted_inventory_only_resumes_exact_set(unregistered, target, nth):
    base = unregistered
    assert run(base, "one", "legacy-projectA") == "legacy"
    assert run(base, "two", "legacy-projectB") == "legacy"
    interrupt(base, "one,two", "migrate", target, nth)
    assert run(base, "third", action="Open a different route.", cap=9000).startswith("blocked")
    assert run(base, "one", "migrate").startswith("blocked")
    assert run(base, "unused", "enroll").startswith("blocked")
    assert run(base, "two,one", "migrate") == "imported 192"
    assert run(base, "one", "inspect") == "projectA complete 96 True"
    assert run(base, "two", "inspect") == "projectB complete 96 True"
    assert run(base, "third", cap=9000).startswith("blocked")
    assert count(base) == 0


def test_recovery_rechecks_legacy_inputs_before_any_more_writes(unregistered):
    base = unregistered
    for n in ["a", "b", "c"]:
        assert run(base, n, "legacy-" + n) == "legacy"
    interrupt(base, "a,b,c", "migrate", ".animation-scope.json")
    last = base / "c/.animation-history.json"
    good = last.read_bytes()
    last.write_text("{}")
    assert run(base, "a,b,c", "migrate").startswith("blocked")
    assert not (base / "b/.animation-scope.json").exists()
    assert run(base, "other", cap=9000).startswith("blocked")
    last.write_bytes(good)
    assert run(base, "a,b,c", "migrate") == "imported 288"
    assert count(base) == 0


@pytest.mark.parametrize("filename", ["identity.json", "inventory.json"])
def test_interrupted_accepted_checkpoint_recovers_without_replay(work, filename):
    interrupt(work, "first", "after-post", filename)
    assert count(work) == 1
    assert run(work, "first", "inspect").startswith("blocked")
    assert run(work, "second", action="A new motion.", cap=999).startswith("blocked")
    assert run(work, "second", "migrate").startswith("blocked")
    assert run(work, "first", "migrate") == "imported 96"
    assert run(work, "first", "inspect") == "fake-generated accepted 96 False"
    assert run(work, "first") == "rendered"
    assert run(work, "first", "inspect") == "fake-generated complete 96 True"
    assert run(work, "second", cap=999).startswith("blocked")
    assert count(work) == 1


def test_pending_migration_will_not_replace_lost_committed_anchor(unregistered):
    base = unregistered
    assert run(base, "one", "legacy-A") == "legacy"
    interrupt(base, "one", "migrate", "inventory.json")
    anchor = base / "one/.animation-scope.json"
    anchor.unlink()
    assert run(base, "one", "migrate").startswith("blocked")
    assert run(base, "two", cap=999).startswith("blocked")
    assert not anchor.exists() and count(base) == 0


def test_v4_upgrade_requires_intact_explicit_inventory(work):
    assert run(work, "first") == "rendered"
    assert run(work, "second", cap=999).startswith("blocked")
    assert run(work, "unused", "as-v4") == "legacy inventory"
    assert run(work, "other", cap=999).startswith("blocked")
    assert run(work, "unused", "enroll").startswith("blocked")
    assert run(work, "first", "migrate").startswith("blocked")
    assert run(work, "second,first", "migrate") == "imported 96"
    assert run(work, "first") == "reused"
    assert run(work, "second", cap=999).startswith("blocked")
    assert count(work) == 1


def test_interrupted_root_join_preserves_known_purchases(work):
    assert run(work, "first") == "rendered"
    interrupt(work, "other", "run", ".animation-credits.ledger", 2)
    assert run(work, "first").startswith("blocked")
    assert run(work, "first", "migrate").startswith("blocked")
    assert run(work, "other", "migrate").startswith("blocked")
    assert run(work, "other,first", "migrate") == "imported 96"
    assert run(work, "first") == "reused"
    assert run(work, "other", cap=999).startswith("blocked")
    assert count(work) == 1


def test_interrupted_migration_rejects_impossible_write_order(unregistered):
    base = unregistered
    for name in ("a", "b"):
        assert run(base, name, "legacy-" + name) == "legacy"
    interrupt(base, "a,b", "migrate", ".animation-scope.json", 2)
    first = base / "a/.animation-scope.json"
    first.unlink()  # b could not be attached if a's binding was never written.
    assert run(base, "a,b", "migrate").startswith("blocked")
    assert not first.exists()
    assert run(base, "third", cap=999).startswith("blocked")
    assert count(base) == 0


def test_empty_setup_recovery_does_not_reset_an_active_store(unregistered):
    base = unregistered
    interrupt(base, "unused", "enroll", "identity.json")
    assert run(base, "first").startswith("blocked")
    assert run(base, "unused", "enroll") == "enrolled"
    assert run(base, "first") == "rendered"
    assert run(base, "unused", "enroll").startswith("blocked")
    assert run(base, "second", cap=999).startswith("blocked")
    assert count(base) == 1
