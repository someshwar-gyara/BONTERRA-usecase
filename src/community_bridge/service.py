"""Business logic (spec §3). Transport-agnostic: the MCP layer and the tests both call this.

Every public method follows the check order of spec §3.6:
identity (done in open_service) -> role -> input validation -> tenant-scoped lookup -> state -> funds.
Every write runs inside one BEGIN IMMEDIATE transaction, so failures leave state unchanged.
"""

from __future__ import annotations

import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from .auth import Caller, Permission, resolve_caller
from .db import connect, write_transaction
from .errors import DomainError
from .money import format_cents, parse_amount
from .models import (
    AssistanceRequest,
    CreateRequestResult,
    DecisionResult,
    FundingSummaryResult,
    FundListResult,
    FundSummary,
    Participant,
    ParticipantListResult,
    Payment,
    PaymentResult,
    RequestListResult,
    RequestResult,
    Totals,
    WhoAmIResult,
)

PURPOSES = ("RENT", "UTILITIES", "TRANSPORTATION", "OTHER")
STATUSES = ("PENDING", "APPROVED", "REJECTED", "PAID")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _validate_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise DomainError("VALIDATION_ERROR", f"{field} must be 1-64 characters of [A-Za-z0-9_.:-]",
                          {"field": field})
    return value


def _optional_text(value: object, field: str, max_len: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DomainError("VALIDATION_ERROR", f"{field} must be a string", {"field": field})
    value = value.strip()
    if len(value) > max_len:
        raise DomainError("VALIDATION_ERROR", f"{field} must be at most {max_len} characters",
                          {"field": field})
    return value or None


class AssistanceService:
    def __init__(self, conn: sqlite3.Connection, caller: Caller):
        self.conn = conn
        self.caller = caller

    # ------------------------------------------------------------------ reads

    def whoami(self) -> WhoAmIResult:
        c = self.caller
        return WhoAmIResult(
            staff_id=c.staff_id, display_name=c.display_name, role=c.role,
            nonprofit_id=c.nonprofit_id, nonprofit_name=c.nonprofit_name,
            permissions=sorted(p.value for p in c.permissions),
        )

    def list_participants(self, search: str | None = None) -> ParticipantListResult:
        self.caller.require(Permission.READ)
        search = _optional_text(search, "search", 100)
        sql = "SELECT id, display_name, active FROM participants WHERE nonprofit_id = ?"
        params: list[object] = [self.caller.nonprofit_id]
        if search:
            sql += " AND display_name LIKE ? ESCAPE '\\'"
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        rows = self.conn.execute(sql + " ORDER BY display_name", params).fetchall()
        return ParticipantListResult(participants=[
            Participant(participant_id=r["id"], display_name=r["display_name"], active=bool(r["active"]))
            for r in rows
        ])

    def list_funds(self) -> FundListResult:
        self.caller.require(Permission.READ)
        return FundListResult(funds=self._fund_summaries())

    def get_funding_summary(self, fund_id: str | None = None) -> FundingSummaryResult:
        self.caller.require(Permission.READ)
        if fund_id is not None:
            _validate_id(fund_id, "fund_id")
        funds = self._fund_summaries(fund_id)
        if fund_id is not None and not funds:
            raise DomainError("NOT_FOUND", "fund not found", {"fund_id": fund_id})

        def total(attr: str) -> int:
            return sum(getattr(f, attr) for f in funds)

        totals = {}
        for name in ("allocation", "committed", "paid", "available", "pending_requested"):
            cents = total(f"{name}_cents")
            totals[name] = format_cents(cents)
            totals[f"{name}_cents"] = cents
        return FundingSummaryResult(nonprofit_id=self.caller.nonprofit_id, totals=Totals(**totals), funds=funds)

    def get_request(self, request_id: str) -> RequestResult:
        self.caller.require(Permission.READ)
        _validate_id(request_id, "request_id")
        return RequestResult(request=self._load_request(request_id))

    def list_requests(self, status: str | None = None, fund_id: str | None = None,
                      participant_id: str | None = None, limit: int = 50) -> RequestListResult:
        self.caller.require(Permission.READ)
        if status is not None and status not in STATUSES:
            raise DomainError("VALIDATION_ERROR", f"status must be one of {', '.join(STATUSES)}",
                              {"field": "status"})
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise DomainError("VALIDATION_ERROR", "limit must be between 1 and 200", {"field": "limit"})
        where, params = ["r.nonprofit_id = ?"], [self.caller.nonprofit_id]
        if status:
            where.append("r.status = ?"); params.append(status)
        if fund_id is not None:
            where.append("r.fund_id = ?"); params.append(_validate_id(fund_id, "fund_id"))
        if participant_id is not None:
            where.append("r.participant_id = ?"); params.append(_validate_id(participant_id, "participant_id"))
        rows = self.conn.execute(
            f"{_REQUEST_SELECT} WHERE {' AND '.join(where)} ORDER BY r.created_at DESC, r.rowid DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
        return RequestListResult(requests=[_row_to_request(r) for r in rows])

    # ----------------------------------------------------------------- writes

    def create_request(self, participant_id: str, fund_id: str, purpose: str, amount: str,
                       description: str | None = None, client_request_id: str | None = None,
                       ) -> CreateRequestResult:
        self.caller.require(Permission.CREATE_REQUEST)
        participant_id = _validate_id(participant_id, "participant_id")
        fund_id = _validate_id(fund_id, "fund_id")
        if purpose not in PURPOSES:
            raise DomainError("VALIDATION_ERROR", f"purpose must be one of {', '.join(PURPOSES)}",
                              {"field": "purpose"})
        amount_cents = parse_amount(amount)
        description = _optional_text(description, "description", 500)
        if purpose == "OTHER" and not description:
            raise DomainError("VALIDATION_ERROR", "description is required when purpose is OTHER",
                              {"field": "description"})
        if client_request_id is not None:
            client_request_id = _validate_id(client_request_id, "client_request_id")

        np_id = self.caller.nonprofit_id
        with write_transaction(self.conn):
            if client_request_id is not None:
                existing = self.conn.execute(
                    "SELECT * FROM assistance_requests WHERE nonprofit_id = ? AND created_by = ? "
                    "AND client_request_id = ?", (np_id, self.caller.staff_id, client_request_id),
                ).fetchone()
                if existing is not None:
                    same = (existing["participant_id"], existing["fund_id"], existing["purpose"],
                            existing["description"], existing["amount_cents"]) == (
                            participant_id, fund_id, purpose, description, amount_cents)
                    if not same:
                        raise DomainError(
                            "IDEMPOTENCY_CONFLICT",
                            "client_request_id was already used with a different payload",
                            {"client_request_id": client_request_id, "request_id": existing["id"]},
                        )
                    return CreateRequestResult(request=self._load_request(existing["id"]), replayed=True)

            participant = self.conn.execute(
                "SELECT active FROM participants WHERE id = ? AND nonprofit_id = ?", (participant_id, np_id)
            ).fetchone()
            if participant is None:
                raise DomainError("NOT_FOUND", "participant not found", {"participant_id": participant_id})
            if not participant["active"]:
                raise DomainError("VALIDATION_ERROR", "participant is inactive",
                                  {"field": "participant_id", "participant_id": participant_id})
            if self.conn.execute("SELECT 1 FROM funds WHERE id = ? AND nonprofit_id = ?",
                                 (fund_id, np_id)).fetchone() is None:
                raise DomainError("NOT_FOUND", "fund not found", {"fund_id": fund_id})

            request_id = f"req_{uuid.uuid4().hex[:16]}"
            self.conn.execute(
                """INSERT INTO assistance_requests
                   (id, nonprofit_id, participant_id, fund_id, purpose, description, amount_cents,
                    status, created_by, created_at, client_request_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)""",
                (request_id, np_id, participant_id, fund_id, purpose, description, amount_cents,
                 self.caller.staff_id, _now(), client_request_id),
            )
            return CreateRequestResult(request=self._load_request(request_id), replayed=False)

    def approve_request(self, request_id: str) -> DecisionResult:
        self.caller.require(Permission.DECIDE_REQUEST)
        _validate_id(request_id, "request_id")
        with write_transaction(self.conn):  # write lock held from here to COMMIT (BR-4)
            req = self._load_request(request_id)
            self._require_status(req, "PENDING", "approve")
            fund = self._fund_summaries(req.fund_id)[0]
            if req.amount_cents > fund.available_cents:
                raise DomainError(
                    "INSUFFICIENT_FUNDS",
                    f"fund {fund.fund_id} has {fund.available} available; request needs {req.amount}",
                    {"fund_id": fund.fund_id, "available_cents": fund.available_cents,
                     "requested_cents": req.amount_cents},
                )
            self._transition(request_id, "PENDING", "APPROVED")
            return DecisionResult(request=self._load_request(request_id),
                                  fund=self._fund_summaries(req.fund_id)[0])

    def reject_request(self, request_id: str, reason: str) -> DecisionResult:
        self.caller.require(Permission.DECIDE_REQUEST)
        _validate_id(request_id, "request_id")
        reason = _optional_text(reason, "reason", 500)
        if not reason:
            raise DomainError("VALIDATION_ERROR", "reason is required", {"field": "reason"})
        with write_transaction(self.conn):
            req = self._load_request(request_id)
            self._require_status(req, "PENDING", "reject")
            self._transition(request_id, "PENDING", "REJECTED", rejection_reason=reason)
            return DecisionResult(request=self._load_request(request_id),
                                  fund=self._fund_summaries(req.fund_id)[0])

    def record_payment(self, request_id: str, payment_reference: str | None = None) -> PaymentResult:
        self.caller.require(Permission.RECORD_PAYMENT)
        _validate_id(request_id, "request_id")
        reference = _optional_text(payment_reference, "payment_reference", 100)
        with write_transaction(self.conn):
            req = self._load_request(request_id)
            if req.status == "PAID":
                assert req.payment is not None
                raise DomainError(
                    "INVALID_TRANSITION",
                    "request is already PAID; payment can only be recorded once",
                    {"request_id": request_id, "current_status": "PAID", "action": "record_payment",
                     "existing_payment_id": req.payment.payment_id},
                )
            self._require_status(req, "APPROVED", "record_payment")
            self.conn.execute(
                """INSERT INTO payments (id, request_id, nonprofit_id, amount_cents, reference,
                   recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (f"pay_{uuid.uuid4().hex[:16]}", request_id, self.caller.nonprofit_id,
                 req.amount_cents, reference, self.caller.staff_id, _now()),
            )
            self._transition(request_id, "APPROVED", "PAID", record_decision=False)
            final = self._load_request(request_id)
            assert final.payment is not None
            return PaymentResult(request=final, payment=final.payment,
                                 fund=self._fund_summaries(req.fund_id)[0])

    # ---------------------------------------------------------------- helpers

    def _require_status(self, req: AssistanceRequest, expected: str, action: str) -> None:
        if req.status != expected:
            raise DomainError(
                "INVALID_TRANSITION",
                f"cannot {action} a request in status {req.status} (requires {expected})",
                {"request_id": req.request_id, "current_status": req.status, "action": action},
            )

    def _transition(self, request_id: str, from_status: str, to_status: str, *,
                    rejection_reason: str | None = None, record_decision: bool = True) -> None:
        if record_decision:
            cur = self.conn.execute(
                """UPDATE assistance_requests SET status = ?, decided_by = ?, decided_at = ?,
                   rejection_reason = ? WHERE id = ? AND nonprofit_id = ? AND status = ?""",
                (to_status, self.caller.staff_id, _now(), rejection_reason, request_id,
                 self.caller.nonprofit_id, from_status),
            )
        else:
            cur = self.conn.execute(
                "UPDATE assistance_requests SET status = ? WHERE id = ? AND nonprofit_id = ? AND status = ?",
                (to_status, request_id, self.caller.nonprofit_id, from_status),
            )
        if cur.rowcount != 1:  # cannot happen under the write lock; fail closed if it does
            raise DomainError("INTERNAL_ERROR", "request changed concurrently; no changes were made")

    def _load_request(self, request_id: str) -> AssistanceRequest:
        row = self.conn.execute(f"{_REQUEST_SELECT} WHERE r.id = ? AND r.nonprofit_id = ?",
                                (request_id, self.caller.nonprofit_id)).fetchone()
        if row is None:  # also the answer for other nonprofits' requests (SEC-4)
            raise DomainError("NOT_FOUND", "request not found", {"request_id": request_id})
        return _row_to_request(row)

    def _fund_summaries(self, fund_id: str | None = None) -> list[FundSummary]:
        sql = """
            SELECT f.id, f.name, f.allocation_cents,
                   COALESCE(SUM(CASE WHEN r.status = 'APPROVED' THEN r.amount_cents END), 0) AS committed,
                   COALESCE(SUM(p.amount_cents), 0) AS paid,
                   COALESCE(SUM(CASE WHEN r.status = 'PENDING' THEN r.amount_cents END), 0) AS pending
            FROM funds f
            LEFT JOIN assistance_requests r ON r.fund_id = f.id
            LEFT JOIN payments p ON p.request_id = r.id
            WHERE f.nonprofit_id = ?"""
        params: list[object] = [self.caller.nonprofit_id]
        if fund_id is not None:
            sql += " AND f.id = ?"
            params.append(fund_id)
        rows = self.conn.execute(sql + " GROUP BY f.id ORDER BY f.name", params).fetchall()
        out = []
        for r in rows:
            available = r["allocation_cents"] - r["committed"] - r["paid"]
            out.append(FundSummary(
                fund_id=r["id"], name=r["name"],
                allocation=format_cents(r["allocation_cents"]), allocation_cents=r["allocation_cents"],
                committed=format_cents(r["committed"]), committed_cents=r["committed"],
                paid=format_cents(r["paid"]), paid_cents=r["paid"],
                available=format_cents(available), available_cents=available,
                pending_requested=format_cents(r["pending"]), pending_requested_cents=r["pending"],
            ))
        return out


_REQUEST_SELECT = """
    SELECT r.*, pt.display_name AS participant_name, f.name AS fund_name,
           p.id AS payment_id, p.amount_cents AS payment_amount_cents, p.reference AS payment_reference,
           p.recorded_by AS payment_recorded_by, p.recorded_at AS payment_recorded_at
    FROM assistance_requests r
    JOIN participants pt ON pt.id = r.participant_id
    JOIN funds f ON f.id = r.fund_id
    LEFT JOIN payments p ON p.request_id = r.id"""


def _row_to_request(r: sqlite3.Row) -> AssistanceRequest:
    payment = None
    if r["payment_id"] is not None:
        payment = Payment(
            payment_id=r["payment_id"], amount=format_cents(r["payment_amount_cents"]),
            amount_cents=r["payment_amount_cents"], reference=r["payment_reference"],
            recorded_by=r["payment_recorded_by"], recorded_at=r["payment_recorded_at"],
        )
    return AssistanceRequest(
        request_id=r["id"], participant_id=r["participant_id"], participant_name=r["participant_name"],
        fund_id=r["fund_id"], fund_name=r["fund_name"], purpose=r["purpose"], description=r["description"],
        amount=format_cents(r["amount_cents"]), amount_cents=r["amount_cents"], status=r["status"],
        created_by=r["created_by"], created_at=r["created_at"], client_request_id=r["client_request_id"],
        decided_by=r["decided_by"], decided_at=r["decided_at"], rejection_reason=r["rejection_reason"],
        payment=payment,
    )


@contextmanager
def open_service(db_path: str | os.PathLike[str], staff_id: str | None) -> Iterator[AssistanceService]:
    """Open a connection, authenticate the configured identity, yield a scoped service."""
    conn = connect(db_path)
    try:
        caller = resolve_caller(conn, staff_id)
        yield AssistanceService(conn, caller)
    finally:
        conn.close()
