"""SQLite storage: connection setup, schema and integrity triggers (spec §4)."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "community_bridge.db"


def db_path_from_env() -> Path:
    return Path(os.environ.get("CB_DB_PATH") or DEFAULT_DB_PATH)


def connect(path: str | os.PathLike[str]) -> sqlite3.Connection:
    """Open a connection in autocommit mode; callers open explicit transactions."""
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE takes the write lock *before* any read, so check-then-update
    sequences (e.g. available-balance check + approval) cannot interleave (BR-4).
    Any exception rolls back everything (BR-6)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


SCHEMA = """
CREATE TABLE nonprofits (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE staff (
    id           TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
    display_name TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('CASE_WORKER','PROGRAM_MANAGER','FINANCE')),
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);

CREATE TABLE participants (
    id           TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
    display_name TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);

CREATE TABLE funds (
    id               TEXT PRIMARY KEY,
    nonprofit_id     TEXT NOT NULL REFERENCES nonprofits(id),
    name             TEXT NOT NULL,
    allocation_cents INTEGER NOT NULL CHECK (allocation_cents >= 0),
    currency         TEXT NOT NULL DEFAULT 'USD' CHECK (currency = 'USD')
);

CREATE TABLE assistance_requests (
    id                TEXT PRIMARY KEY,
    nonprofit_id      TEXT NOT NULL REFERENCES nonprofits(id),
    participant_id    TEXT NOT NULL REFERENCES participants(id),
    fund_id           TEXT NOT NULL REFERENCES funds(id),
    purpose           TEXT NOT NULL CHECK (purpose IN ('RENT','UTILITIES','TRANSPORTATION','OTHER')),
    description       TEXT,
    amount_cents      INTEGER NOT NULL CHECK (amount_cents > 0),
    status            TEXT NOT NULL DEFAULT 'PENDING'
                      CHECK (status IN ('PENDING','APPROVED','REJECTED','PAID')),
    created_by        TEXT NOT NULL REFERENCES staff(id),
    created_at        TEXT NOT NULL,
    client_request_id TEXT,
    decided_by        TEXT REFERENCES staff(id),
    decided_at        TEXT,
    rejection_reason  TEXT,
    UNIQUE (nonprofit_id, created_by, client_request_id)
);
CREATE INDEX ix_requests_fund_status ON assistance_requests(fund_id, status);
CREATE INDEX ix_requests_np_created ON assistance_requests(nonprofit_id, created_at);

CREATE TABLE payments (
    id           TEXT PRIMARY KEY,
    request_id   TEXT NOT NULL UNIQUE REFERENCES assistance_requests(id),
    nonprofit_id TEXT NOT NULL REFERENCES nonprofits(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reference    TEXT,
    recorded_by  TEXT NOT NULL REFERENCES staff(id),
    recorded_at  TEXT NOT NULL
);

-- ---- Integrity triggers: defense in depth below the service layer ----

-- A request's participant and fund must belong to the request's nonprofit.
CREATE TRIGGER trg_request_same_tenant BEFORE INSERT ON assistance_requests
WHEN (SELECT nonprofit_id FROM participants WHERE id = NEW.participant_id) IS NOT NEW.nonprofit_id
  OR (SELECT nonprofit_id FROM funds WHERE id = NEW.fund_id) IS NOT NEW.nonprofit_id
BEGIN SELECT RAISE(ABORT, 'tenant mismatch'); END;

-- New requests always start PENDING with no decision.
CREATE TRIGGER trg_request_insert_pending BEFORE INSERT ON assistance_requests
WHEN NEW.status <> 'PENDING' OR NEW.decided_by IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'requests must start PENDING'); END;

-- Submitted request content is immutable (BR-2).
CREATE TRIGGER trg_request_immutable BEFORE UPDATE ON assistance_requests
WHEN NEW.id IS NOT OLD.id OR NEW.nonprofit_id IS NOT OLD.nonprofit_id
  OR NEW.participant_id IS NOT OLD.participant_id OR NEW.fund_id IS NOT OLD.fund_id
  OR NEW.purpose IS NOT OLD.purpose OR NEW.description IS NOT OLD.description
  OR NEW.amount_cents IS NOT OLD.amount_cents OR NEW.created_by IS NOT OLD.created_by
  OR NEW.created_at IS NOT OLD.created_at OR NEW.client_request_id IS NOT OLD.client_request_id
BEGIN SELECT RAISE(ABORT, 'request fields are immutable'); END;

-- Only PENDING->APPROVED, PENDING->REJECTED, APPROVED->PAID (BR-1).
CREATE TRIGGER trg_request_transition BEFORE UPDATE OF status ON assistance_requests
WHEN NOT ((OLD.status = 'PENDING'  AND NEW.status IN ('APPROVED','REJECTED'))
       OR (OLD.status = 'APPROVED' AND NEW.status = 'PAID'))
BEGIN SELECT RAISE(ABORT, 'illegal status transition'); END;

-- Approval may never exceed the fund's available balance (BR-4).
CREATE TRIGGER trg_request_no_overspend BEFORE UPDATE OF status ON assistance_requests
WHEN NEW.status = 'APPROVED' AND OLD.status = 'PENDING'
 AND NEW.amount_cents > (
     SELECT f.allocation_cents - COALESCE((
         SELECT SUM(r.amount_cents) FROM assistance_requests r
         WHERE r.fund_id = f.id AND r.status IN ('APPROVED','PAID')), 0)
     FROM funds f WHERE f.id = NEW.fund_id)
BEGIN SELECT RAISE(ABORT, 'insufficient funds'); END;

-- Payment only for an APPROVED request, for exactly its amount, same tenant (FR-6).
CREATE TRIGGER trg_payment_valid BEFORE INSERT ON payments
WHEN (SELECT status FROM assistance_requests WHERE id = NEW.request_id) IS NOT 'APPROVED'
  OR (SELECT amount_cents FROM assistance_requests WHERE id = NEW.request_id) IS NOT NEW.amount_cents
  OR (SELECT nonprofit_id FROM assistance_requests WHERE id = NEW.request_id) IS NOT NEW.nonprofit_id
BEGIN SELECT RAISE(ABORT, 'invalid payment'); END;

-- Payments are append-only.
CREATE TRIGGER trg_payment_no_update BEFORE UPDATE ON payments
BEGIN SELECT RAISE(ABORT, 'payments are immutable'); END;
CREATE TRIGGER trg_payment_no_delete BEFORE DELETE ON payments
BEGIN SELECT RAISE(ABORT, 'payments are immutable'); END;

-- Allocations are fixed (A3).
CREATE TRIGGER trg_fund_allocation_fixed BEFORE UPDATE OF allocation_cents ON funds
BEGIN SELECT RAISE(ABORT, 'fund allocation is fixed'); END;
"""


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
