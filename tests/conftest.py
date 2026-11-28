from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from community_bridge.db import connect
from community_bridge.errors import DomainError
from community_bridge.seed import reset_database
from community_bridge.service import open_service

RENT = "fund_cb_rent"          # $10,000.00
TRANSIT = "fund_cb_transit"    # $500.00
HO_HOUSING = "fund_ho_housing"  # Harbor Outreach fund
P1 = "par_cb_001"
HO_P1 = "par_ho_001"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return reset_database(tmp_path / "test.db")


class Api:
    """Calls the service as a given fixture identity (one connection per call, like the server)."""

    def __init__(self, db_path: Path):
        self.db_path = db_path

    def __call__(self, staff_id: str | None, method: str, *args, **kwargs):
        with open_service(self.db_path, staff_id) as svc:
            return getattr(svc, method)(*args, **kwargs)

    def error(self, staff_id: str | None, method: str, *args, **kwargs) -> DomainError:
        with pytest.raises(DomainError) as info:
            self(staff_id, method, *args, **kwargs)
        return info.value

    # convenience
    def create(self, amount: str = "300.00", fund: str = RENT, participant: str = P1,
               staff: str = "cb-caseworker", **kw):
        return self(staff, "create_request", participant, fund, kw.pop("purpose", "RENT"), amount, **kw).request

    def fund(self, fund_id: str = RENT, staff: str = "cb-finance"):
        return self(staff, "get_funding_summary", fund_id).funds[0]


@pytest.fixture
def api(db: Path) -> Api:
    return Api(db)


def snapshot(db_path: Path) -> list[tuple]:
    """Every business row; used to prove failed actions leave state unchanged (BR-6)."""
    conn = connect(db_path)
    try:
        rows = []
        for table in ("assistance_requests", "payments", "funds", "participants", "staff"):
            rows += [(table, *tuple(r)) for r in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
        return rows
    finally:
        conn.close()


def raw(db_path: Path) -> sqlite3.Connection:
    return connect(db_path)
