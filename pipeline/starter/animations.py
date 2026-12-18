"""Optional, local, operator-controlled image-to-video. No global provider settings.

Mutating methods run under the starter's output lock. The fsynced ledger is the
authority, including an attempt's state. Individual JSON receipts are projections,
not permission to submit if a file is removed. No network call in constructors.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import io
import os
from pathlib import Path
import re
import tempfile

from PIL import Image

from ..animation_credits import (
    CreditLedger, LEDGER_NAME, SettlementConflict, atomic_json, bound_path, integer_credits, read_json,
)
from ..composition_quality import sha
from ..project_store import canonical_hash
from .brief import Animation
from . import credential_scope
from .magic_hour import ESTIMATE, MODEL, RESOLUTION, SECONDS, TEXT_FREE, MagicHour, safe_id
from .media import normalize_animation
from .setup import KNOWN_TOKEN, Problem, Settings
from .visuals import _fit

PROFILE = "ltx_480p_test_v1"
MAX_IMAGE = 20 * 1024 * 1024
PENDING = {"draft", "queued", "pending", "processing", "rendering"}
REJECTED = {"canceled", "cancelled", "error"}
HEX = re.compile("[0-9a-f]{64}")


def identity(spec: Animation) -> str:
    """Editorial changes and renamed files must not purchase identical motion twice."""
    return canonical_hash([spec.profile, MODEL, RESOLUTION, spec.seconds, "16:9", False,
                           spec.sha256, spec.action + TEXT_FREE])


def estimate(brief):
    return ESTIMATE * len({identity(a) for a in brief.animations.values()})


def seed_bytes(spec, media_dir):
    try:
        path = bound_path(media_dir, Path(media_dir) / spec.filename)
        if not path.is_file() or not 0 < path.stat().st_size <= MAX_IMAGE:
            raise ValueError
        with path.open("rb") as stream:
            data = stream.read(MAX_IMAGE + 1)
        if len(data) > MAX_IMAGE or hashlib.sha256(data).hexdigest() != spec.sha256:
            raise ValueError
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
            if (Image.registered_extensions()[path.suffix] != image.format
                    or image.width < 1280 or image.width * 9 != image.height * 16
                    or image.width * image.height > 24_000_000 or image.n_frames != 1
                    or image.getexif().get(274, 1) != 1):
                raise ValueError
            image.load()
        return data  # immutable snapshot; the upload does not reopen this path
    except Exception:
        raise Problem("Check the approved unlinked 16:9 seed, SHA-256, format and size (720p+, 20 MiB max).") from None


def check_seeds(brief, media_dir):
    for spec in brief.animations.values():
        # Also defend Python callers that bypassed model validation via model_copy.
        Animation.model_validate(spec.model_dump())
        _fit(spec.attribution, 1460, 32, 24)
        seed_bytes(spec, media_dir)


def authorize(brief, settings, cap):
    if type(cap) is not int or not 0 <= cap <= 1_000_000_000:
        raise Problem("Provide an integer animation credit ceiling.")
    if not brief.animations:
        if cap:
            raise Problem("No animation requested; remove the animation allowance.")
        return
    if not cap or settings is None:
        raise Problem("Animation is off. Explicitly set --allow-animation-credits for reviewed images.")
    settings.validate_animation()
    if any(key in brief.model_dump_json() for key in settings.secrets):
        raise Problem("Remove provider credentials from the brief.")


def _binding(key, salt):
    return hmac.new(key.encode("ascii"), bytes.fromhex(salt), "sha256").hexdigest()


def _manifest_evidence(root):
    """Check the starter's normal and interrupted output locations, including v2 manifests."""
    paths = [root / "episode_project.json"]
    for child in root.iterdir():
        if child.is_symlink():
            raise ValueError
        if child.is_dir() and child.name != "animation-receipts":
            if (child / ".promoting").is_symlink():
                raise ValueError
            paths.extend([child / "episode_project.json", child / ".promoting" / "episode_project.json"])
    for path in paths:
        if path.is_symlink():
            raise ValueError
        if not path.exists():
            continue
        data = read_json(path)
        records = data.get("episode", {}).get("animation_requests", {})
        billed = data.get("costs", {}).get("magic_hour_credits", 0)
        animated = any(shot.get("asset_type") == "concept_animation"
                       or "animation-receipts/" in shot.get("asset_path", "") for shot in data.get("shots", ()))
        generated = {row.get("request") for row in data.get("rights", ())
                     if row.get("rights") == "generated_output_review_required"}
        if (not isinstance(records, dict) or ((billed or animated) and not records)
                or not generated.issubset(records)):
            raise ValueError
        for request, record in records.items():
            yield request, record


def _remember(folder, ledger):
    # Keep a second witness *outside* the directory being protected. A crash
    # before this write cannot have submitted this job; the reservation is first.
    atomic_json(folder.parent / ".animation-history.json",
                {"binding": ledger.data["binding"], "requests": sorted(ledger.holds)})


def _open(folder, key):
    root = folder.parent
    witness = bound_path(root, root / ".animation-history.json")
    evidence = list(_manifest_evidence(root))
    if not (folder / "owner.json").exists() and (witness.exists() or evidence):
        raise ValueError
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or any(p.is_symlink() for p in folder.iterdir()):
        raise ValueError
    owner = folder / "owner.json"
    if not owner.exists():
        if any(folder.iterdir()):
            raise ValueError
        salt = os.urandom(32).hex()
        ledger = CreditLedger(folder)
        ledger.data["binding"] = _binding(key, salt)
        ledger.save()
        atomic_json(owner, {"salt": salt})
    else:
        if not (folder / LEDGER_NAME).is_file():
            raise ValueError
        salt = read_json(owner)["salt"]
        ledger = CreditLedger(folder)
        if ledger.data.get("checksum") != ledger.digest():
            raise ValueError
        if not hmac.compare_digest(_binding(key, salt), ledger.data["binding"]):
            raise Problem("This output root belongs to a different Magic Hour key. Use the original key.")
    if witness.exists():
        history = read_json(witness)
        if (history["binding"] != ledger.data["binding"] or not isinstance(history["requests"], list)
                or not set(history["requests"]).issubset(ledger.holds)):
            raise ValueError
    for request, record in evidence:
        hold = ledger.holds[request]
        if (not hold.get("settled") or hold["attempt"]["state"] != "complete"
                or record["request"] != request or record["project_id"] != hold["attempt"]["project_id"]
                or record["credits_charged"] != hold["credits_charged"]):
            raise ValueError
    # A partial restore must never create an empty ledger over orphan receipts.
    for entry in folder.glob("*.json"):
        if entry != owner and entry.stem not in ledger.holds:
            raise ValueError
    for request, hold in ledger.holds.items():
        attempt = hold["attempt"]
        state = attempt["state"]
        exposure = hold["credits_charged"]
        if "settlement_conflict" in hold:
            if not ledger.data["frozen"] or not hold.get("settled"):
                raise ValueError
            exposure = max(exposure, integer_credits(hold["settlement_conflict"]["later_credits"]))
        project = attempt.get("project_id")
        settled = hold.get("settled", False)
        if type(settled) is not bool or (settled and exposure is None):
            raise ValueError
        if project is not None:
            safe_id(project)
        if state == "rejected":
            if project and "scope_id" not in ledger.data and settled and not hold.get("settlement_conflict"):
                # V3 treated error/canceled as a final invoice. Carry its report
                # as provisional, never as proof of a refund. Persist on enrollment.
                settled = hold["settled"] = False
                hold["reserved_credits"] = max(ESTIMATE, hold["reserved_credits"])
                attempt["accounting_uncertain"] = True
            if settled and not HEX.fullmatch(attempt.get("evidence_sha256", "")):
                raise ValueError
            if not settled and (not project or not attempt.get("accounting_uncertain")):
                raise ValueError
        if (hold["receipt"] != request + ".json" or hold["estimated_credits"] != ESTIMATE
                or state not in {"unknown", "accepted", "rejected", "complete"}
                or (state in {"accepted", "complete"} and not safe_id(attempt.get("project_id")))
                or (state == "unknown" and attempt.get("project_id") is not None)
                or (state != "rejected" and (state == "complete") != settled)
                or (hold.get("settled") and hold["reserved_credits"] != exposure)
                or (not settled and hold["reserved_credits"] < max(ESTIMATE, exposure or 0))):
            raise ValueError
    return ledger


def enroll(settings, roots=(), *, new=False):
    return credential_scope.enroll(settings, roots, new=new, opener=_open)


class Jobs:
    def __init__(self, root: Path, settings: Settings, *, create=False):
        settings.validate_animation()
        self._settings = settings
        self._keys = settings.secrets
        self.folder = root / "animation-receipts"
        self.client = MagicHour(settings.magic_hour_key)
        self.submitted = set()
        with self._guard(create=create):
            pass

    @contextmanager
    def _guard(self, *, create=False):
        with credential_scope.coordinated(self.folder.parent, self._settings, create=create,
                                          opener=_open, remember=_remember) as group:
            self.ledger, self._others, self._checkpoint = group
            for ledger in (self.ledger, *self._others):
                for hold in ledger.holds.values():
                    for name in ("project_id", "evidence_sha256"):
                        value = hold["attempt"].get(name)
                        if value is not None and self._sensitive(value):
                            raise Problem(credential_scope.RESTORE)
            yield

    @property
    def held_credits(self):
        return credential_scope.exposure((self.ledger, *self._others))

    def receipt(self, request):
        if request not in self.ledger.holds:
            raise Problem("No such request in this output root.")
        hold = self.ledger.holds[request]
        return {"request": request, "profile": PROFILE, "model": MODEL, "seconds": SECONDS,
                "resolution": RESOLUTION, "native_1080p": False, "approved_for_edit": False,
                **{k: hold[k] for k in ("authorized_cap", "estimated_credits", "reserved_credits", "credits_charged")},
                **hold["attempt"], "settled": bool(hold.get("settled")),
                "settlement_conflict": "settlement_conflict" in hold}

    def _record(self, request, *, charge=None, terminal=False):
        if charge is None:
            self.ledger.save()
        else:
            try:
                self.ledger.reconcile(request, charge, terminal=terminal)
            except SettlementConflict:
                self._checkpoint()
                atomic_json(self.folder / (request + ".json"), self.receipt(request))
                raise Problem("Settlement conflict; spending frozen. Verify billing, do not resubmit.") from None
        self._checkpoint()
        atomic_json(self.folder / (request + ".json"), self.receipt(request))

    def plan(self, specs, cap):
        with self._guard():
            self._plan(specs, cap)

    def _plan(self, specs, cap):
        if type(cap) is not int or not 0 < cap <= 1_000_000_000:
            raise Problem("Explicit animation credit ceiling required.")
        for spec in specs.values():
            Animation.model_validate(spec.model_dump())
        wanted = {identity(a) for a in specs.values()}
        new = wanted - self.ledger.holds.keys()
        held = self.held_credits
        for other in self._others:
            if new.intersection(other.holds):
                raise Problem("Animation already recorded in another output root. Resume the original; no duplicate.")
            if new and other.data["frozen"]:
                raise Problem("Spending frozen in another registered root. Check that credential's history.")
            if new and any(h["attempt"]["state"] in {"unknown", "accepted"}
                           or h["attempt"].get("accounting_uncertain") for h in other.holds.values()):
                raise Problem("Unresolved purchase in another registered root. Recover it before starting new work.")
        if new and self.ledger.data["frozen"]:
            raise Problem("New animation spending frozen. Collect existing projects only.")
        for request, hold in self.ledger.holds.items():
            state = hold["attempt"]["state"]
            if "settlement_conflict" in hold and (new or request in wanted):
                raise Problem("Settlement conflict; spending frozen. Verify billing, do not resubmit.")
            if new and hold["attempt"].get("accounting_uncertain") and request not in wanted:
                raise Problem("Unresolved charge. Collect the same ID first.")
            if state == "unknown" and (new or request in wanted):
                raise Problem("Unknown animation submission. Check animation-status and reconcile before new work.")
            if state == "rejected" and request in wanted:
                raise Problem("This animation was rejected. Check the receipt. This request will not be repeated.")
            if new and state == "accepted" and request not in wanted:
                raise Problem("Collect the pending animation before starting a different request.")
        if new and held + len(new) * ESTIMATE > cap:
            raise Problem(f"Animation ceiling too low: {held} credits held or settled plus {len(new) * ESTIMATE} estimated.")

    def _sensitive(self, value):
        return KNOWN_TOKEN.search(value) is not None or any(key in value for key in self._keys)

    def _accept(self, request, project_id, evidence=None):
        project_id = safe_id(project_id)
        if self._sensitive(project_id) or any(
                row["attempt"].get("project_id") == project_id for ledger in (self.ledger, *self._others) for row in ledger.holds.values()):
            raise Problem("Unexpected or duplicate project ID. Reconcile the unknown request.")
        attempt = self.ledger.holds[request]["attempt"]
        if evidence:
            attempt["evidence_sha256"] = evidence
        attempt.update(state="accepted", project_id=project_id)
        self._record(request)  # ID first, even if a charge is absent or malformed.

    def resolve(self, request, evidence_sha256, *, project_id=None, rejected_credits=None):
        """Operator attestation only; never conclude that an HTTP error is free."""
        with self._guard():
            self._resolve(request, evidence_sha256, project_id, rejected_credits)

    def _resolve(self, request, evidence_sha256, project_id, rejected_credits):
        if (not HEX.fullmatch(evidence_sha256) or self._sensitive(evidence_sha256)
                or (project_id is None) == (rejected_credits is None)):
            raise Problem("Supply the SHA-256 of your billing evidence and exactly one known outcome.")
        receipt = self.receipt(request)
        awaiting_final = (receipt["state"] == "rejected" and not receipt["settled"]
                          and rejected_credits is not None)
        if receipt["state"] != "unknown" and not awaiting_final:
            raise Problem("Only an unknown submission or unconfirmed rejection can be reconciled manually.")
        attempt = self.ledger.holds[request]["attempt"]
        if project_id is not None:
            self._accept(request, project_id, evidence=evidence_sha256)
        else:
            integer_credits(rejected_credits)
            attempt.update(state="rejected", evidence_sha256=evidence_sha256, accounting_uncertain=False)
            self._record(request, charge=rejected_credits, terminal=True)

    def _submit(self, spec, media_dir, cap):
        request = identity(spec)
        self._plan({1: spec}, cap)
        image = seed_bytes(spec, media_dir)
        try:
            if integer_credits(self.client.balance()) < ESTIMATE:
                raise Problem("Insufficient available Magic Hour credits. No animation requested.")
        except (ValueError, TypeError):
            raise Problem("Could not verify Magic Hour credit availability. No animation requested.") from None
        # Reserve before even asking for an upload URL. A lost response, crash,
        # redirect or malformed success cannot silently put us back at 'new'.
        attempt = {"state": "unknown", "phase": "upload", "seed_sha256": spec.sha256,
                   "project_id": None, "media_validated": False}
        self.ledger.reserve(request, ESTIMATE, cap, request + ".json", attempt=attempt)
        _remember(self.folder, self.ledger)
        self._record(request)
        try:
            asset = self.client.upload(image, spec.filename.rsplit(".", 1)[1])
            attempt["phase"] = "generation"
            self._record(request)
            self.submitted.add(request)
            result = self.client.create(asset, spec.action, spec.seconds)
            self._accept(request, result.get("id"))
        except Exception:
            raise Problem("Animation attempt interrupted or uncertain. Inspect animation-status; do not resubmit.") from None
        if "credits_charged" in result:
            self._charge(request, result, terminal=False)

    def _charge(self, request, data, *, terminal):
        item = self.ledger.holds[request]["attempt"]
        try:
            charge = integer_credits(data.get("credits_charged"))
        except ValueError:
            item["accounting_uncertain"] = True
            self._record(request)
            raise Problem("Animation charge missing or invalid. Reservation retained. Collect the same ID.") from None
        item["accounting_uncertain"] = item["state"] == "rejected"
        if terminal:
            item["state"] = "complete"
        self._record(request, charge=charge, terminal=terminal)

    def _poll(self, request):
        row = self.receipt(request)
        if row["state"] not in {"accepted", "complete"}:
            raise Problem("No accepted project available to collect. Check animation-status.")
        data = self.client.poll(row["project_id"])
        state = data.get("status")
        # An omitted ID can never establish successful completion. Even an
        # unassignable reply must not lower the hold or discard a larger risk.
        if ("id" in data or state == "complete") and data.get("id") != row["project_id"]:
            item = self.ledger.holds[request]["attempt"]
            item["accounting_uncertain"] = True
            try:
                possible = integer_credits(data.get("credits_charged"))
            except ValueError:
                self._record(request)
                raise Problem("Missing charge or project identity. Collect the same ID.") from None
            if possible > row["reserved_credits"] or row["settled"]:
                self._record(request, charge=possible, terminal=False)
            else:
                self._record(request)
            raise Problem("Unexpected project identity. Verify the receipt before continuing.")
        if row["state"] == "complete":
            # A fresh signed URL is not another settlement. Inspect the
            # exposure BEFORE rejecting a changed status (including error).
            item = self.ledger.holds[request]["attempt"]
            try:
                reported = integer_credits(data.get("credits_charged"))
            except ValueError:
                item["accounting_uncertain"] = True
                self._record(request)
                raise Problem("Missing or invalid refresh charge. Collect the same ID.") from None
            if reported != row["credits_charged"] or state != "complete":
                # Keep the original terminal outcome and record the larger
                # possible exposure, even for an unexpected provider status.
                self._record(request, charge=reported, terminal=state == "complete")
                raise Problem("Unexpected settlement status. Reconcile the original project.")
            if row.get("accounting_uncertain"):
                item["accounting_uncertain"] = False
                self._record(request)
            return data
        if not isinstance(state, str) or state not in PENDING | REJECTED | {"complete"}:
            if "credits_charged" in data:
                self._charge(request, data, terminal=False)
            raise Problem("Unrecognized animation result. Collect only the same project later.")
        if state in REJECTED:
            item = self.ledger.holds[request]["attempt"]
            item.update(state="rejected", provider_status=state, accounting_uncertain=True)
            self._charge(request, data, terminal=False)
            raise Problem("Animation rejected or canceled. Hold retained. Verify final billing before resolution.")
        if state == "complete" or "credits_charged" in data:
            self._charge(request, data, terminal=state == "complete")
        if state in PENDING:
            raise Problem("Animation pending. Run animation-collect later or resume this brief with the same output.")
        return data

    def collect(self, request):
        """GET-only recovery. Never needs a seed, a narration take, or another POST."""
        with self._guard():
            return self._collect(request)

    def _collect(self, request):
        row = self.receipt(request)
        raw, ready = (self.folder / (request + suffix) for suffix in (".raw.mp4", ".mp4"))
        if row["settlement_conflict"]:
            raise Problem("Settlement conflict; spending frozen. Verify billing, do not resubmit.")
        if (row["state"] == "complete" and row["media_validated"]
                and ready.is_file() and sha(ready) == row["sha256"]):
            return ready
        item = self.ledger.holds[request]["attempt"]
        item["media_validated"] = False
        self._record(request)
        if row["state"] != "complete" or not raw.is_file() or sha(raw) != row.get("raw_sha256"):
            data = self._poll(request)
            payload = self.client.download(data)
            with tempfile.TemporaryDirectory(dir=self.folder) as scratch:
                partial = Path(scratch) / "source.mp4"
                partial.write_bytes(payload)
                partial.replace(raw)
            item.update(raw_sha256=sha(raw))
            self._record(request)
        with tempfile.TemporaryDirectory(dir=self.folder) as scratch:
            partial = Path(scratch) / "clip.mp4"
            try:
                details = normalize_animation(raw, partial)
            except Exception:
                raise Problem("Animation failed technical validation. Inspect the retained raw file; no new request.") from None
            partial.replace(ready)
        item.update(media_validated=True, sha256=sha(ready), **details)
        self._record(request)
        return ready

    def finish(self, specs, media_dir, cap, clips):
        for spec in specs.values():
            Animation.model_validate(spec.model_dump())
        with self._guard():
            return self._finish(specs, media_dir, cap, clips)

    def _finish(self, specs, media_dir, cap, clips):
        self._plan(specs, cap)
        # Recover every existing job before even considering another POST.
        receipts = {}
        for i, spec in sorted(specs.items(), key=lambda pair: identity(pair[1]) not in self.ledger.holds):
            request = identity(spec)
            if request not in self.ledger.holds:
                self._submit(spec, media_dir, cap)
            clips[i] = self._collect(request)
            receipts[i] = self.receipt(request)
        return receipts
