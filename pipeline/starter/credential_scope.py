"""One local user's Magic Hour credential inventory, not a provider account.

A separate signed head pins the current index; pending changes block spending.
Existing receipt directories remain authoritative for purchase attempts.
No lock timeout, lease expiry or price estimate can clear a durable hold.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import copy
import hashlib
import hmac
import json
import os
from pathlib import Path

from ..animation_credits import LEDGER_NAME, atomic_json, read_json, root_lock
from .setup import KNOWN_TOKEN, Problem

ANCHOR = ".animation-scope.json"
HISTORY = ".animation-history.json"
STORE = "animation-credentials-v1"
RESTORE = ("Credential history incomplete or changed. Restore the original private store, "
           "key and registered output roots. Do not re-enroll or retry.")


def _tag(key, purpose, value):
    encoded = json.dumps([purpose, value], sort_keys=True, allow_nan=False).encode()
    return hmac.new(key.encode("ascii"), encoded, hashlib.sha256).hexdigest()


def _store(key):
    # No arbitrary per-job state-path override: output changes must not evade the guard.
    return Path.home() / ".video-pipeline" / STORE / _tag(key, "credential-v1", "")


def _signed_save(path, key, value):
    atomic_json(path, {"record": value, "tag": _tag(key, path.name, value)})


def _verified(path, key):
    if path.is_symlink() or not path.is_file():
        raise Problem(RESTORE)
    document = read_json(path)
    value = document["record"]
    if not hmac.compare_digest(document["tag"], _tag(key, path.name, value)):
        raise Problem(RESTORE)
    return value


def _location(path, settings):
    path = Path(path)
    if path.is_symlink():
        raise Problem(RESTORE)
    # Keep local paths private, and never persist a configured key in a path.
    location = str(path.resolve(strict=True))
    if any(key in location for key in settings.secrets) or KNOWN_TOKEN.search(location):
        raise Problem("Use a private output path without credential material.")
    return location


@contextmanager
def _lock(key, *, enrolling=False):
    home = _store(key)
    try:
        for path in (home.parent.parent, home.parent, home):
            if path.is_symlink():
                raise Problem(RESTORE)
            if enrolling:
                path.mkdir(mode=0o700, exist_ok=True)
            if not path.is_dir():
                raise Problem("No registration for this credential (missing store or different key). "
                              "Use animation-enroll only for first setup; otherwise restore history.")
        with root_lock(home):
            yield home / "inventory.json"
    except RuntimeError as error:
        if "busy" in str(error):
            raise Problem("Credential or output root busy. Wait for the active operation.") from None
        raise
    except (OSError, ValueError, KeyError, AttributeError, TypeError, OverflowError):
        raise Problem(RESTORE) from None


def _entry(ledger):
    return {"binding": ledger.data["binding"], "revision": ledger.data["revision"],
            "checksum": ledger.data["checksum"]}


def _anchor(key, book, location, ledger):
    return {"id": book["id"], "location": _tag(key, "output-root", location),
            "binding": ledger.data["binding"]}


def _pin(key, book):
    """Bind a separate signed witness to this exact inventory, not just its ID."""
    return {"phase": "active", "id": book["id"], "generation": book.get("generation", 0),
            "digest": _tag(key, "inventory-head-v5", book)}


def _active(index, key):
    marker = _verified(index.with_name("identity.json"), key)
    if isinstance(marker, dict) and marker.get("phase") == "pending":
        raise Problem("Interrupted registration or checkpoint. Stop generation. Verify all roots "
                      "and follow the animation-enroll recovery instructions in docs/ANIMATION.md.")
    if isinstance(marker, str):
        raise Problem("Unpinned V4 history. Verify all roots before explicit upgrade; see docs/ANIMATION.md.")
    book = _verified(index, key)
    if not book.get("generation") or marker != _pin(key, book):
        raise Problem(RESTORE)
    return book


def _attached_entry(book, ledger):
    """Predict the first scoped CreditLedger.save(), including legacy normalization."""
    projected = copy(ledger)
    projected.data = dict(ledger.data, scope_id=book["id"], revision=1)
    projected.data["checksum"] = projected.digest()
    return _entry(projected)


def _unbound(location, ledger):
    path = Path(location) / ANCHOR
    if "scope_id" in ledger.data or "revision" in ledger.data or path.exists() or path.is_symlink():
        raise Problem(RESTORE)


def _publish(index, key, plan, ledgers):
    """Roll forward only the writes of a verified plan. No provider access."""
    target = plan["target"]
    for location in sorted(plan["attach"]):
        ledger = ledgers[location]
        if "scope_id" not in ledger.data:
            ledger.data["scope_id"] = target["id"]
            ledger.save()
        if _entry(ledger) != target["roots"][location]:
            raise Problem(RESTORE)
        path = Path(location) / ANCHOR
        anchor = _anchor(key, target, location, ledger)
        if path.exists() or path.is_symlink():
            if _verified(path, key) != anchor:
                raise Problem(RESTORE)
        else:
            _signed_save(path, key, anchor)
    _signed_save(index, key, target)
    _signed_save(index.with_name("identity.json"), key, _pin(key, target))
    return target


def _commit(index, key, ledgers, previous=None):
    """Write intent under the credential lock before any binding or inventory change."""
    target = {"id": previous["id"] if previous else os.urandom(32).hex(),
              "generation": previous.get("generation", 0) + 1 if previous else 1, "roots": {}}
    attach = {}
    for location, ledger in ledgers.items():
        if previous and location in previous["roots"]:
            target["roots"][location] = _entry(ledger)
        else:
            _unbound(location, ledger)
            attach[location] = ledger.data["checksum"]
            target["roots"][location] = _attached_entry(target, ledger)
    if previous and not previous["roots"].keys() <= target["roots"].keys():
        raise Problem(RESTORE)
    plan = {"phase": "pending", "before": _pin(key, previous) if previous else None,
            "target": target, "attach": attach}
    _signed_save(index.with_name("identity.json"), key, plan)
    return _publish(index, key, plan, ledgers)


def _check_ledger(folder, key, opener):
    # Never let the v2/v3 initializer create a ledger while verifying history.
    if (not (folder / LEDGER_NAME).is_file() or not (folder / "owner.json").is_file()
            or not (folder.parent / HISTORY).is_file()):
        raise Problem(RESTORE)
    ledger = opener(folder, key)
    # A witness ahead of the ledger is already rejected by opener. A missing
    # request in the witness requires investigation rather than a free retry.
    if set(read_json(folder.parent / HISTORY)["requests"]) != set(ledger.holds):
        raise Problem(RESTORE)
    return ledger


def exposure(ledgers):
    """Count distinct confirmed projects, not motion hashes. Unknown attempts stay separate."""
    total = 0
    projects = {}
    for ledger in ledgers:
        for request, hold in ledger.holds.items():
            item = hold["attempt"]
            project = item.get("project_id")
            if project is not None:
                signature = (request, item["state"], hold["credits_charged"],
                             hold["reserved_credits"], bool(hold.get("settlement_conflict")))
                if project in projects:
                    if signature != projects[project] or not hold.get("settled"):
                        raise Problem("Conflicting or unresolved project history. Reconcile before using this key.")
                    continue
                projects[project] = signature
            total += hold["reserved_credits"]
    return total


def _verify_recovery(index, key, plan, ledgers):
    """Require an exact, intact inventory and a possible prefix of the planned writes."""
    target, attach = plan["target"], plan["attach"]
    if ledgers.keys() != target["roots"].keys():
        raise Problem(RESTORE)
    published = False
    if index.exists() or index.is_symlink():
        current = _verified(index, key)
        published = current == target
        if not published and _pin(key, current) != plan["before"]:
            raise Problem(RESTORE)
    elif plan["before"] is not None:
        raise Problem(RESTORE)

    # A commit writes ledger, then anchor, in sorted order. After the first
    # incomplete root, no later new binding can legitimately be present.
    incomplete = False
    for location in sorted(ledgers):
        ledger = ledgers[location]
        entry = target["roots"][location]
        anchor = Path(location) / ANCHOR
        if "scope_id" not in ledger.data:
            _unbound(location, ledger)
            if (published or ledger.data["checksum"] != attach.get(location)
                    or _attached_entry(target, ledger) != entry):
                raise Problem(RESTORE)
            incomplete = True
            continue
        if (ledger.data["scope_id"] != target["id"] or _entry(ledger) != entry
                or (location in attach and incomplete)):
            raise Problem(RESTORE)
        if not anchor.exists() and not anchor.is_symlink() and location in attach and not published:
            incomplete = True
        elif _verified(anchor, key) != _anchor(key, target, location, ledger):
            raise Problem(RESTORE)


def enroll(settings, roots, *, new, opener):
    """Register, explicitly upgrade an intact V4 store, or resume a pending V5 change."""
    settings.validate_animation()
    key = settings.magic_hour_key
    if bool(roots) == bool(new):
        raise Problem("Confirm a new credential OR supply the complete inventory of existing roots.")
    with _lock(key, enrolling=True) as index, ExitStack() as locks:
        locations = sorted(_location(r, settings) for r in roots)
        if len(set(locations)) != len(locations):
            raise Problem("List each existing output root once.")
        pending = previous = None
        if any(p.name != "submission.lock" for p in index.parent.iterdir()):
            marker = _verified(index.with_name("identity.json"), key)
            if isinstance(marker, dict) and marker.get("phase") == "pending":
                pending = marker
                if locations != sorted(pending["target"]["roots"]):
                    raise Problem("Recovery requires the exact original inventory of output roots.")
            elif isinstance(marker, str) and locations:
                # V4 signed only a stable ID. Never trust its inventory alone:
                # require the operator's independent, full, nonempty list too.
                previous = _verified(index, key)
                if (set(previous) != {"id", "roots"} or previous["id"] != marker
                        or locations != sorted(previous["roots"])):
                    raise Problem(RESTORE)
            else:
                raise Problem("Registration or previous history exists. Never overwrite it; restore the original store.")
        ledgers = {}
        for location in locations:
            if not Path(location).is_dir():
                raise Problem(RESTORE)
            locks.enter_context(root_lock(location))
            ledger = _check_ledger(Path(location) / "animation-receipts", key, opener)
            if previous and (ledger.data.get("scope_id") != previous["id"]
                             or _entry(ledger) != previous["roots"][location]
                             or _verified(Path(location) / ANCHOR, key) != _anchor(key, previous, location, ledger)):
                raise Problem(RESTORE)
            ledgers[location] = ledger
        held = exposure(ledgers.values())
        if pending:
            _verify_recovery(index, key, pending, ledgers)
            _publish(index, key, pending, ledgers)
        else:
            _commit(index, key, ledgers, previous)
        return held


@contextmanager
def coordinated(root, settings, *, create, opener, remember):
    """Hold the credential lock across local reservation, submission and reconciliation."""
    key = settings.magic_hour_key
    with _lock(key) as index:
        location = _location(root, settings)
        book = _active(index, key)
        ledgers = {}
        for path, entry in book["roots"].items():
            other = Path(path)
            if _location(other, settings) != path:
                raise Problem(RESTORE)
            ledger = _check_ledger(other / "animation-receipts", key, opener)
            if (ledger.data.get("scope_id") != book["id"] or entry["binding"] != ledger.data["binding"]
                    or ledger.data["revision"] < entry["revision"]
                    or (ledger.data["revision"] == entry["revision"] and _entry(ledger) != entry)
                    or _verified(other / ANCHOR, key) != _anchor(key, book, path, ledger)):
                raise Problem(RESTORE)
            ledgers[path] = ledger
        exposure(ledgers.values())
        if location not in ledgers:
            folder = root / "animation-receipts"
            if not create or any(p.exists() or p.is_symlink() for p in (folder, root / ANCHOR, root / HISTORY)):
                raise Problem(RESTORE)
            ledger = opener(folder, key)
            remember(folder, ledger)
            ledgers[location] = ledger

        def checkpoint():
            nonlocal book
            if (book["roots"].keys() != ledgers.keys()
                    or any(_entry(item) != book["roots"][name] for name, item in ledgers.items())):
                if _active(index, key) != book:
                    raise Problem(RESTORE)
                book = _commit(index, key, ledgers, book)

        checkpoint()
        others = tuple(item for name, item in ledgers.items() if name != location)
        yield ledgers[location], others, checkpoint
