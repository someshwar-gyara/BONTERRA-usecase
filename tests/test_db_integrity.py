"""Storage-level invariants that hold even if the service layer is bypassed (AC-18), and OPS-2 reset."""

import sqlite3

import pytest

from community_bridge.seed import reset_database
from conftest import TRANSIT, raw


def _counts(db):
    conn = raw(db)
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("nonprofits", "staff", "participants", "funds", "assistance_requests", "payments")}
    finally:
        conn.close()


def test_reset_is_repeatable_and_clears_activity(api, db):
    seeded = _counts(db)
    assert seeded == {"nonprofits": 2, "staff": 7, "participants": 6, "funds": 5,
                      "assistance_requests": 0, "payments": 0}
    api.create()
    reset_database(db)
    reset_database(db)
    assert _counts(db) == seeded


def test_trigger_blocks_overspend_bypassing_service(api, db):
    rid = api.create("500.01", fund=TRANSIT).request_id
    with pytest.raises(sqlite3.IntegrityError, match="insufficient funds"):
        raw(db).execute("UPDATE assistance_requests SET status='APPROVED' WHERE id=?", (rid,))


def test_trigger_blocks_illegal_transition_and_edits(api, db):
    rid = api.create("10.00").request_id
    conn = raw(db)
    with pytest.raises(sqlite3.IntegrityError, match="illegal status transition"):
        conn.execute("UPDATE assistance_requests SET status='PAID' WHERE id=?", (rid,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE assistance_requests SET amount_cents=1 WHERE id=?", (rid,))
    with pytest.raises(sqlite3.IntegrityError, match="invalid payment"):
        conn.execute("INSERT INTO payments VALUES ('pay_x', ?, 'np_community_bridge', 1000, NULL, 'cb-finance', 'now')", (rid,))
    with pytest.raises(sqlite3.IntegrityError, match="fixed"):
        conn.execute("UPDATE funds SET allocation_cents = 99999999 WHERE id=?", (TRANSIT,))


def test_unique_payment_per_request(api, db):
    rid = api.create("10.00").request_id
    api("cb-manager", "approve_request", rid)
    conn = raw(db)
    conn.execute("INSERT INTO payments VALUES ('pay_1', ?, 'np_community_bridge', 1000, NULL, 'cb-finance', 'now')", (rid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO payments VALUES ('pay_2', ?, 'np_community_bridge', 1000, NULL, 'cb-finance', 'now')", (rid,))


def test_trigger_blocks_cross_tenant_request(db):
    with pytest.raises(sqlite3.IntegrityError, match="tenant mismatch"):
        raw(db).execute(
            "INSERT INTO assistance_requests (id, nonprofit_id, participant_id, fund_id, purpose, amount_cents,"
            " created_by, created_at) VALUES ('req_x', 'np_community_bridge', 'par_cb_001', 'fund_ho_housing',"
            " 'RENT', 100, 'cb-caseworker', 'now')")
