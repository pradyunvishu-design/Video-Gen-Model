"""Durability/locking contract; entirely local, no provider calls."""
import subprocess
import sys

import pytest

from pipeline.animation_credits import CreditLedger, bound_path, root_lock


def test_os_releases_lock_after_worker_is_killed(tmp_path):
    command = [sys.executable, '-u', '-c',
               'import sys,time; from pipeline.animation_credits import root_lock; '
               'lock=root_lock(sys.argv[1]); lock.__enter__(); print("locked",flush=True); time.sleep(30)',
               str(tmp_path)]
    worker = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert worker.stdout.readline().strip() == b'locked'
        with pytest.raises(RuntimeError, match='busy'):
            with root_lock(tmp_path):
                pass
    finally:
        worker.kill()
        worker.communicate(timeout=5)
    assert (tmp_path / 'submission.lock').is_file()
    with root_lock(tmp_path):
        pass


def test_ledger_lifetime_and_permanent_freeze(tmp_path):
    with root_lock(tmp_path) as root:
        ledger = CreditLedger(root)
        ledger.reserve('a' * 64, 216, 500, 'first.json')
        ledger.reconcile('a' * 64, 600, terminal=True)
    with root_lock(tmp_path) as root:
        ledger = CreditLedger(root)
        assert ledger.holds['a' * 64]['reserved_credits'] == 600
        with pytest.raises(RuntimeError, match='frozen'):
            ledger.reserve('b' * 64, 216, 10000, 'second.json')


def test_invalid_charge_does_not_release_hold(tmp_path):
    with root_lock(tmp_path) as root:
        ledger = CreditLedger(root)
        ledger.reserve('a' * 64, 216, 500, 'first.json')
        for invalid in [None, -1, '0', 1.2, True, float('nan')]:
            with pytest.raises(ValueError):
                ledger.reconcile('a' * 64, invalid, terminal=True)
        assert CreditLedger(root).holds['a' * 64]['reserved_credits'] == 216


def test_terminal_refund_is_not_permission_to_resubmit_same_identity(tmp_path):
    with root_lock(tmp_path) as root:
        ledger = CreditLedger(root)
        ledger.reserve('a' * 64, 216, 500, 'first.json')
        ledger.reconcile('a' * 64, 0, terminal=True)
        assert CreditLedger(root).holds['a' * 64]['reserved_credits'] == 0
        with pytest.raises(RuntimeError, match='Reconcile'):
            ledger.reserve('a' * 64, 216, 500, 'first.json')


def test_bound_path_rejects_escape(tmp_path):
    with pytest.raises(ValueError):
        bound_path(tmp_path, tmp_path / '..' / 'outside.mp4')


@pytest.mark.parametrize("later,terminal", [(0, True), (121, True), (90, False)])
def test_settlement_cannot_be_rewritten_or_reopened(tmp_path, later, terminal):
    with root_lock(tmp_path) as root:
        key = "a" * 64
        ledger = CreditLedger(root)
        ledger.reserve(key, 96, 300, "first.json")
        ledger.reconcile(key, 96)
        assert ledger.reconcile(key, 90, terminal=True) == 90
        assert ledger.reconcile(key, 90, terminal=True) == 90
        with pytest.raises(RuntimeError, match="conflict"):
            ledger.reconcile(key, later, terminal=terminal)
        recovered = CreditLedger(root)
        assert recovered.data["frozen"]
        assert recovered.holds[key]["settled"]
        assert recovered.holds[key]["credits_charged"] == 90
        assert recovered.holds[key]["reserved_credits"] >= max(90, later)
        with pytest.raises(RuntimeError, match="frozen"):
            recovered.reserve("b" * 64, 96, 9999, "other.json")
        with pytest.raises(RuntimeError, match="conflict"):
            recovered.reconcile(key, 90, terminal=True)
