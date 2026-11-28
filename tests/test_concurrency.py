"""BR-4 / BR-5: competing approvals and payments cannot overspend or double-apply (AC-10, AC-11).

Each worker thread uses its own SQLite connection (exactly like concurrent MCP tool calls, which the
SDK runs in worker threads). A barrier releases all workers at once to maximize contention.
"""

import threading

import pytest

from community_bridge.errors import DomainError
from community_bridge.service import open_service
from conftest import TRANSIT, raw

ROUNDS = 5


def _race(db, staff, method, request_ids):
    barrier = threading.Barrier(len(request_ids))
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(rid):
        with open_service(db, staff) as svc:
            barrier.wait()
            try:
                getattr(svc, method)(rid)
                code = "OK"
            except DomainError as e:
                code = e.code
        with lock:
            outcomes.append(code)

    threads = [threading.Thread(target=worker, args=(rid,)) for rid in request_ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return outcomes


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_competing_approvals_cannot_overspend(api, db, round_):
    # 10 x $100.00 requests against the $500.00 transit fund
    ids = [api.create("100.00", fund=TRANSIT).request_id for _ in range(10)]
    outcomes = _race(db, "cb-manager", "approve_request", ids)
    assert sorted(outcomes) == ["INSUFFICIENT_FUNDS"] * 5 + ["OK"] * 5
    f = api.fund(TRANSIT)
    assert (f.committed, f.available) == ("500.00", "0.00")
    approved = raw(db).execute(
        "SELECT COUNT(*) FROM assistance_requests WHERE fund_id=? AND status='APPROVED'", (TRANSIT,)
    ).fetchone()[0]
    assert approved == 5


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_same_request_approved_concurrently_once(api, db, round_):
    rid = api.create("100.00", fund=TRANSIT).request_id
    outcomes = _race(db, "cb-manager", "approve_request", [rid] * 8)
    assert sorted(outcomes) == ["INVALID_TRANSITION"] * 7 + ["OK"]
    assert api.fund(TRANSIT).committed == "100.00"


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_concurrent_payment_retries_pay_once(api, db, round_):
    rid = api.create("100.00", fund=TRANSIT).request_id
    api("cb-manager", "approve_request", rid)
    outcomes = _race(db, "cb-finance", "record_payment", [rid] * 8)
    assert sorted(outcomes) == ["INVALID_TRANSITION"] * 7 + ["OK"]
    assert raw(db).execute("SELECT COUNT(*) FROM payments WHERE request_id=?", (rid,)).fetchone()[0] == 1
    f = api.fund(TRANSIT)
    assert (f.paid, f.committed, f.available) == ("100.00", "0.00", "400.00")
