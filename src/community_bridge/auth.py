"""Caller identity resolution and permission matrix (spec §6: SEC-1..SEC-4).

Identity is supplied by trusted configuration (the launcher's CB_STAFF_ID environment variable),
never by tool arguments. It is re-resolved against the database on every call.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import Enum

from .errors import DomainError


class Permission(str, Enum):
    READ = "READ"
    CREATE_REQUEST = "CREATE_REQUEST"
    DECIDE_REQUEST = "DECIDE_REQUEST"  # approve / reject
    RECORD_PAYMENT = "RECORD_PAYMENT"


ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "CASE_WORKER": frozenset({Permission.READ, Permission.CREATE_REQUEST}),
    "PROGRAM_MANAGER": frozenset({Permission.READ, Permission.DECIDE_REQUEST}),
    "FINANCE": frozenset({Permission.READ, Permission.RECORD_PAYMENT}),
}


@dataclass(frozen=True)
class Caller:
    staff_id: str
    display_name: str
    role: str
    nonprofit_id: str
    nonprofit_name: str

    @property
    def permissions(self) -> frozenset[Permission]:
        return ROLE_PERMISSIONS.get(self.role, frozenset())

    def require(self, permission: Permission) -> None:
        if permission not in self.permissions:
            raise DomainError(
                "FORBIDDEN",
                f"role {self.role} is not permitted to perform {permission.value}",
                {"role": self.role, "required_permission": permission.value},
            )


def resolve_caller(conn: sqlite3.Connection, staff_id: str | None) -> Caller:
    """Map a trusted staff identity to role + nonprofit. Missing/unknown/inactive -> UNAUTHENTICATED."""
    if not staff_id or not staff_id.strip():
        raise DomainError("UNAUTHENTICATED", "no caller identity configured (set CB_STAFF_ID)")
    row = conn.execute(
        """SELECT s.id, s.display_name, s.role, s.active, s.nonprofit_id, n.name AS nonprofit_name
           FROM staff s JOIN nonprofits n ON n.id = s.nonprofit_id WHERE s.id = ?""",
        (staff_id.strip(),),
    ).fetchone()
    if row is None or not row["active"]:
        # Same message for unknown and inactive: do not reveal which staff ids exist.
        raise DomainError("UNAUTHENTICATED", "caller identity is unknown or inactive")
    return Caller(
        staff_id=row["id"],
        display_name=row["display_name"],
        role=row["role"],
        nonprofit_id=row["nonprofit_id"],
        nonprofit_name=row["nonprofit_name"],
    )
