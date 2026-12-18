"""Crash-recoverable OS locking and durable, monotonic lifetime credit holds.

The ledger is deliberately separate from receipts: deleting a receipt cannot
erase a paid attempt. Callers hold root_lock for every ledger/receipt mutation.
No automatic refund or unfreeze is supported; provider uncertainty is a hold.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


MAX_CREDITS = 1_000_000_000
MAX_JSON_BYTES = 4 * 1024 * 1024
LEDGER_NAME = '.animation-credits.ledger'


def integer_credits(value):
    if type(value) is not int or not 0 <= value <= MAX_CREDITS:
        raise ValueError('Credits must be a finite nonnegative integer within bounds')
    return value


def bound_path(root, path):
    root, path = Path(root).resolve(), Path(path)
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError('Animation file must remain directly inside its root')
    return path


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    bound_path(path.parent, path)
    encoded = json.dumps(value, indent=2, allow_nan=False).encode('utf-8')
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError('Animation metadata exceeds size limit')
    fd, temporary = tempfile.mkstemp(prefix='.animation-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if os.name != 'nt':
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path):
    path = Path(path)
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError('Animation metadata exceeds size limit')
    try:
        return json.loads(path.read_text(encoding='utf-8'),
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError):
        raise ValueError('Invalid animation metadata') from None


@contextmanager
def root_lock(root):
    """Nonblocking exclusive byte/file lock; the OS releases it after a crash.

    The file is permanent. Never unlink it: doing so creates competing inodes
    on POSIX and would allow a second owner while the first is still running.
    """
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = bound_path(root, root / 'submission.lock')
    handle = open(path, 'a+b')
    acquired = False
    try:
        if os.name == 'nt':
            import msvcrt
            if path.stat().st_size == 0:
                handle.write(b'\0')
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError('Animation root is busy; retry later') from None
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError('Animation root is busy; retry later') from None
        acquired = True
        yield root
    finally:
        if acquired:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class SettlementConflict(RuntimeError):
    """The first terminal charge is immutable, even on a later GET."""


class CreditLedger:
    def __init__(self, root):
        self.path = bound_path(root, Path(root) / LEDGER_NAME)
        self.data = read_json(self.path) if self.path.exists() else {
            'version': 1, 'frozen': False, 'holds': {}}
        if (not isinstance(self.data, dict) or self.data.get('version') != 1
                or type(self.data.get('frozen')) is not bool
                or not isinstance(self.data.get('holds'), dict)):
            raise ValueError('Invalid animation credit ledger')
        for key, item in self.data['holds'].items():
            if not re.fullmatch('[0-9a-f]{64}', key) or not isinstance(item, dict):
                raise ValueError('Invalid animation credit ledger')
            integer_credits(item.get('reserved_credits'))
            integer_credits(item.get('estimated_credits'))
            if item.get('credits_charged') is not None:
                integer_credits(item['credits_charged'])
            if not isinstance(item.get('receipt'), str) or Path(item['receipt']).name != item['receipt']:
                raise ValueError('Invalid animation receipt reference')

    @property
    def holds(self):
        return self.data['holds']

    def digest(self):
        # Detect accidental edits or partial transfers, not hostile writers.
        body = {k: v for k, v in self.data.items() if k != 'checksum'}
        return hashlib.sha256(json.dumps(body, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def save(self):
        if 'scope_id' in self.data:
            self.data['revision'] = self.data.get('revision', 0) + 1
        if 'binding' in self.data:
            self.data['checksum'] = self.digest()
        atomic_json(self.path, self.data)

    def reserve(self, key, estimate, cap, receipt, *, attempt=None):
        integer_credits(cap)
        integer_credits(estimate)
        if key in self.holds:
            raise RuntimeError('Reconcile existing animation hold; do not resubmit')
        if self.data['frozen']:
            raise RuntimeError('Animation spending is frozen after an overrun or settlement conflict')
        if sum(item['reserved_credits'] for item in self.holds.values()) + estimate > cap:
            raise RuntimeError('Explainer lifetime credit cap would be exceeded')
        self.holds[key] = {'reserved_credits': estimate, 'estimated_credits': estimate,
                           'credits_charged': None, 'receipt': receipt, 'authorized_cap': cap}
        if attempt is not None:
            # Commit the in-flight identity and reservation together.
            self.holds[key]['attempt'] = attempt
        self.save()

    def reconcile(self, key, charge, *, terminal=False):
        charge = integer_credits(charge)
        hold = self.holds[key]
        if hold.get('settled'):
            message = 'Settlement conflict: spending frozen; verify provider billing'
            if 'settlement_conflict' in hold:
                raise SettlementConflict(message)
            if terminal and charge == hold['credits_charged']:
                return hold['reserved_credits']
            # Refreshing an expired download is not evidence of a refund.
            # Preserve the first final charge and the larger possible exposure.
            hold['settlement_conflict'] = {'later_credits': charge, 'terminal': terminal}
            hold['reserved_credits'] = max(hold['reserved_credits'], charge)
            self.data['frozen'] = True
            self.save()
            raise SettlementConflict(message)
        hold['credits_charged'] = charge
        # Only a valid terminal provider charge settles the reservation. The
        # identity remains in the ledger permanently, even for a full refund.
        hold['reserved_credits'] = charge if terminal else max(hold['reserved_credits'], charge)
        hold['settled'] = terminal
        if charge > hold['estimated_credits']:
            self.data['frozen'] = True
        self.save()
        return hold['reserved_credits']
