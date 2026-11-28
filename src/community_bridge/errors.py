"""Domain error type shared by the service and MCP layers (spec §5 error codes)."""

from __future__ import annotations

import json
from typing import Any

ERROR_CODES = {
    "UNAUTHENTICATED",
    "FORBIDDEN",
    "VALIDATION_ERROR",
    "NOT_FOUND",
    "INVALID_TRANSITION",
    "INSUFFICIENT_FUNDS",
    "IDEMPOTENCY_CONFLICT",
    "INTERNAL_ERROR",
}


class DomainError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        assert code in ERROR_CODES, code
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    def __repr__(self) -> str:
        return f"DomainError({self.code!r}, {self.message!r}, {self.details!r})"
