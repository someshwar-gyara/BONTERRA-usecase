"""Repeatable setup/reset command (OPS-2). Separate from server startup.

Usage:
    python -m community_bridge.seed            # reset the DB at CB_DB_PATH (or data/community_bridge.db)
    python -m community_bridge.seed --db PATH
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path

from .db import connect, create_schema, db_path_from_env

NONPROFITS = [
    ("np_community_bridge", "Community Bridge"),
    ("np_harbor_outreach", "Harbor Outreach"),
]

# (staff_id, nonprofit_id, display_name, role, active) -- fixture identities (synthetic)
STAFF = [
    ("cb-caseworker", "np_community_bridge", "Casey Rivera", "CASE_WORKER", 1),
    ("cb-manager", "np_community_bridge", "Morgan Lee", "PROGRAM_MANAGER", 1),
    ("cb-finance", "np_community_bridge", "Frankie Chen", "FINANCE", 1),
    ("cb-inactive", "np_community_bridge", "Former Staff Member", "PROGRAM_MANAGER", 0),
    ("ho-caseworker", "np_harbor_outreach", "Taylor Brooks", "CASE_WORKER", 1),
    ("ho-manager", "np_harbor_outreach", "Jamie Ortiz", "PROGRAM_MANAGER", 1),
    ("ho-finance", "np_harbor_outreach", "Drew Nakamura", "FINANCE", 1),
]

# (participant_id, nonprofit_id, display_name, active)
PARTICIPANTS = [
    ("par_cb_001", "np_community_bridge", "Jordan Ellis", 1),
    ("par_cb_002", "np_community_bridge", "Sam Patel", 1),
    ("par_cb_003", "np_community_bridge", "Avery Kim", 1),
    ("par_cb_004", "np_community_bridge", "Riley Moore (inactive)", 0),
    ("par_ho_001", "np_harbor_outreach", "Quinn Harper", 1),
    ("par_ho_002", "np_harbor_outreach", "Rowan Bailey", 1),
]

# (fund_id, nonprofit_id, name, allocation_cents)
FUNDS = [
    ("fund_cb_rent", "np_community_bridge", "Emergency Rent Fund", 1_000_000),       # $10,000.00
    ("fund_cb_utility", "np_community_bridge", "Utility Relief Grant", 500_000),     # $5,000.00
    ("fund_cb_transit", "np_community_bridge", "Transportation Assistance", 50_000), # $500.00
    ("fund_ho_housing", "np_harbor_outreach", "Harbor Housing Fund", 800_000),       # $8,000.00
    ("fund_ho_general", "np_harbor_outreach", "General Emergency Fund", 250_000),    # $2,500.00
]


def seed(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN")
    conn.executemany("INSERT INTO nonprofits VALUES (?, ?)", NONPROFITS)
    conn.executemany("INSERT INTO staff VALUES (?, ?, ?, ?, ?)", STAFF)
    conn.executemany("INSERT INTO participants VALUES (?, ?, ?, ?)", PARTICIPANTS)
    conn.executemany(
        "INSERT INTO funds (id, nonprofit_id, name, allocation_cents) VALUES (?, ?, ?, ?)", FUNDS
    )
    conn.execute("COMMIT")


def reset_database(path: str | os.PathLike[str]) -> Path:
    """Drop and recreate all tables with schema + seed data. Idempotent.

    Drops objects in place rather than deleting the file, so it also works on Windows while
    another process (e.g. a running server) has the database open.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = OFF")
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        conn.execute("BEGIN IMMEDIATE")
        for table in tables:  # indexes and triggers are dropped with their tables
            conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.execute("COMMIT")
        conn.execute("PRAGMA foreign_keys = ON")
        create_schema(conn)
        seed(conn)
    finally:
        conn.close()
    return path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Reset and seed the Community Bridge database.")
    parser.add_argument("--db", help="database path (default: $CB_DB_PATH or data/community_bridge.db)")
    args = parser.parse_args(argv)
    path = reset_database(args.db or db_path_from_env())
    print(f"Database reset and seeded: {path}")
    print("Fixture identities (set CB_STAFF_ID):")
    for staff_id, np_id, name, role, active in STAFF:
        print(f"  {staff_id:<14} {role:<16} {np_id}{'' if active else '  (inactive)'}")


if __name__ == "__main__":
    main()
