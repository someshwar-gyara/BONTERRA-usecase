"""Request state machine, budget math, insufficient funds, retries (FR-3..8, BR-1,2,5,6)."""

from conftest import P1, RENT, TRANSIT, raw, snapshot


# ---- AC-1..3: the worked example from the brief ---------------------------------------------

def test_brief_example_create_approve_pay(api):
    req = api.create("300.00")
    assert req.status == "PENDING" and req.amount_cents == 30000
    f = api.fund()
    assert (f.allocation, f.committed, f.paid, f.available, f.pending_requested) == \
           ("10000.00", "0.00", "0.00", "10000.00", "300.00")          # creating reserves nothing

    approved = api("cb-manager", "approve_request", req.request_id)
    assert approved.request.status == "APPROVED" and approved.request.decided_by == "cb-manager"
    assert (approved.fund.committed, approved.fund.paid, approved.fund.available) == ("300.00", "0.00", "9700.00")

    paid = api("cb-finance", "record_payment", req.request_id, "SIM-0001")
    assert paid.request.status == "PAID"
    assert paid.payment.amount_cents == 30000 and paid.payment.reference == "SIM-0001"
    assert (paid.fund.committed, paid.fund.paid, paid.fund.available) == ("0.00", "300.00", "9700.00")

    got = api("cb-caseworker", "get_request", req.request_id).request
    assert got.status == "PAID" and got.payment.payment_id == paid.payment.payment_id


def test_reject_leaves_funding_unchanged(api):  # AC-4
    req = api.create("250.00")
    before = api.fund()
    res = api("cb-manager", "reject_request", req.request_id, "  Duplicate of earlier request  ")
    assert res.request.status == "REJECTED"
    assert res.request.rejection_reason == "Duplicate of earlier request"
    after = api.fund()
    assert (after.committed_cents, after.paid_cents, after.available_cents) == \
           (before.committed_cents, before.paid_cents, before.available_cents)
    assert after.pending_requested_cents == 0


def test_reject_requires_reason(api):
    req = api.create()
    assert api.error("cb-manager", "reject_request", req.request_id, "   ").code == "VALIDATION_ERROR"
    assert api("cb-manager", "get_request", req.request_id).request.status == "PENDING"


# ---- AC-5/6: insufficient funding -----------------------------------------------------------

def test_insufficient_funds_leaves_state_unchanged(api, db):
    first = api.create("400.00", fund=TRANSIT)          # transit fund = 500.00
    api("cb-manager", "approve_request", first.request_id)
    big = api.create("100.01", fund=TRANSIT)
    before = snapshot(db)
    err = api.error("cb-manager", "approve_request", big.request_id)
    assert err.code == "INSUFFICIENT_FUNDS"
    assert err.details == {"fund_id": TRANSIT, "available_cents": 10000, "requested_cents": 10001}
    assert snapshot(db) == before
    assert api("cb-manager", "get_request", big.request_id).request.status == "PENDING"


def test_approve_exactly_available_amount(api):
    req = api.create("500.00", fund=TRANSIT)
    res = api("cb-manager", "approve_request", req.request_id)
    assert res.fund.available == "0.00" and res.fund.committed == "500.00"


def test_paid_amounts_still_count_against_fund(api):
    a = api.create("300.00", fund=TRANSIT)
    api("cb-manager", "approve_request", a.request_id)
    api("cb-finance", "record_payment", a.request_id)
    b = api.create("200.01", fund=TRANSIT)
    assert api.error("cb-manager", "approve_request", b.request_id).code == "INSUFFICIENT_FUNDS"


def test_pending_requests_may_exceed_fund_but_approvals_cannot(api):
    reqs = [api.create("300.00", fund=TRANSIT) for _ in range(3)]   # 900 pending on a 500 fund
    assert api.fund(TRANSIT).pending_requested == "900.00"
    api("cb-manager", "approve_request", reqs[0].request_id)
    assert api.error("cb-manager", "approve_request", reqs[1].request_id).code == "INSUFFICIENT_FUNDS"
    api("cb-manager", "reject_request", reqs[1].request_id, "insufficient funds")
    f = api.fund(TRANSIT)
    assert (f.committed, f.available, f.pending_requested) == ("300.00", "200.00", "300.00")


def test_cent_exactness(api):  # AC-20
    for amt in ("0.10", "0.20"):
        api("cb-manager", "approve_request", api.create(amt).request_id)
    f = api.fund()
    assert f.committed_cents == 30 and f.committed == "0.30" and f.available == "9999.70"


# ---- AC-7..9: transitions, repeated approvals and payment retries -----------------------------

def test_repeated_approval_does_not_double_reserve(api, db):
    req = api.create("300.00")
    api("cb-manager", "approve_request", req.request_id)
    before = snapshot(db)
    err = api.error("cb-manager", "approve_request", req.request_id)
    assert err.code == "INVALID_TRANSITION" and err.details["current_status"] == "APPROVED"
    assert snapshot(db) == before
    assert api.fund().committed == "300.00"


def test_payment_retry_is_rejected_and_reports_existing_payment(api, db):
    req = api.create("300.00")
    api("cb-manager", "approve_request", req.request_id)
    first = api("cb-finance", "record_payment", req.request_id)
    before = snapshot(db)
    err = api.error("cb-finance", "record_payment", req.request_id)
    assert err.code == "INVALID_TRANSITION"
    assert err.details["current_status"] == "PAID"
    assert err.details["existing_payment_id"] == first.payment.payment_id
    assert snapshot(db) == before
    f = api.fund()
    assert (f.paid, f.committed, f.available) == ("300.00", "0.00", "9700.00")
    conn = raw(db)
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 1


def test_illegal_transitions(api, db):
    pending = api.create()
    rejected = api.create()
    api("cb-manager", "reject_request", rejected.request_id, "no")
    paid = api.create()
    api("cb-manager", "approve_request", paid.request_id)
    api("cb-finance", "record_payment", paid.request_id)
    approved = api.create()
    api("cb-manager", "approve_request", approved.request_id)

    before = snapshot(db)
    cases = [
        ("cb-finance", "record_payment", pending.request_id, "PENDING"),
        ("cb-finance", "record_payment", rejected.request_id, "REJECTED"),
        ("cb-manager", "approve_request", rejected.request_id, "REJECTED"),
        ("cb-manager", "approve_request", paid.request_id, "PAID"),
        ("cb-manager", "reject_request", approved.request_id, "APPROVED"),
        ("cb-manager", "reject_request", paid.request_id, "PAID"),
        ("cb-manager", "reject_request", rejected.request_id, "REJECTED"),
    ]
    for staff, method, rid, status in cases:
        args = (rid, "reason") if method == "reject_request" else (rid,)
        err = api.error(staff, method, *args)
        assert (err.code, err.details["current_status"]) == ("INVALID_TRANSITION", status), (method, status)
    assert snapshot(db) == before


# ---- creation validation & idempotency (AC-15, AC-16) ---------------------------------------

def test_create_validation(api, db):
    before = snapshot(db)
    bad = [
        dict(amount="0"), dict(amount="-5"), dict(amount="1.234"), dict(amount="abc"),
        dict(amount="1e3"), dict(amount="1000000.01"), dict(amount=300),
        dict(purpose="FOOD"), dict(purpose="OTHER"),                       # OTHER needs description
        dict(description="x" * 501), dict(participant="bad id!"), dict(participant="par_cb_004"),  # inactive
    ]
    for kw in bad:
        amount = kw.pop("amount", "10.00")
        participant = kw.pop("participant", P1)
        err = api.error("cb-caseworker", "create_request", participant, RENT,
                        kw.pop("purpose", "RENT"), amount, **kw)
        assert err.code == "VALIDATION_ERROR", (amount, participant, err)
    assert api.error("cb-caseworker", "create_request", "par_nope", RENT, "RENT", "1.00").code == "NOT_FOUND"
    assert api.error("cb-caseworker", "create_request", P1, "fund_nope", "RENT", "1.00").code == "NOT_FOUND"
    assert snapshot(db) == before


def test_other_purpose_with_description(api):
    req = api.create("45.00", purpose="OTHER", description="Replacement work boots")
    assert req.purpose == "OTHER" and req.description == "Replacement work boots"


def test_idempotent_create(api, db):
    first = api("cb-caseworker", "create_request", P1, RENT, "RENT", "300.00", None, "form-123")
    again = api("cb-caseworker", "create_request", P1, RENT, "RENT", "300", None, "form-123")
    assert not first.replayed and again.replayed
    assert again.request.request_id == first.request.request_id
    err = api.error("cb-caseworker", "create_request", P1, RENT, "RENT", "301.00", None, "form-123")
    assert err.code == "IDEMPOTENCY_CONFLICT" and err.details["request_id"] == first.request.request_id
    assert raw(db).execute("SELECT COUNT(*) FROM assistance_requests").fetchone()[0] == 1
    # without a key, each call is a new request
    api.create("300.00"); api.create("300.00")
    assert raw(db).execute("SELECT COUNT(*) FROM assistance_requests").fetchone()[0] == 3


def test_list_requests_filters(api):
    a = api.create("10.00")
    b = api.create("20.00", fund=TRANSIT)
    api("cb-manager", "approve_request", b.request_id)
    ids = lambda res: [r.request_id for r in res.requests]
    assert ids(api("cb-finance", "list_requests")) == [b.request_id, a.request_id]   # newest first
    assert ids(api("cb-finance", "list_requests", status="APPROVED")) == [b.request_id]
    assert ids(api("cb-finance", "list_requests", fund_id=RENT)) == [a.request_id]
    assert ids(api("cb-finance", "list_requests", limit=1)) == [b.request_id]
    assert api.error("cb-finance", "list_requests", status="DONE").code == "VALIDATION_ERROR"
    assert api.error("cb-finance", "list_requests", limit=0).code == "VALIDATION_ERROR"


def test_summary_totals_and_lookups(api):
    api("cb-manager", "approve_request", api.create("300.00").request_id)
    s = api("cb-caseworker", "get_funding_summary")
    assert s.nonprofit_id == "np_community_bridge" and len(s.funds) == 3
    assert s.totals.allocation == "15500.00" and s.totals.committed == "300.00"
    assert s.totals.available == "15200.00"
    assert {p.participant_id for p in api("cb-finance", "list_participants", "pat").participants} == {"par_cb_002"}
    assert api("cb-finance", "list_participants", "%").participants == []      # LIKE wildcard escaped
    assert len(api("cb-finance", "list_funds").funds) == 3
    assert api.error("cb-finance", "get_funding_summary", "fund_nope").code == "NOT_FOUND"
