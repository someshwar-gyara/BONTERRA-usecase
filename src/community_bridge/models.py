"""Structured output models. These double as the MCP tools' output schemas (spec §5)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

RequestStatus = Literal["PENDING", "APPROVED", "REJECTED", "PAID"]
Purpose = Literal["RENT", "UTILITIES", "TRANSPORTATION", "OTHER"]
Role = Literal["CASE_WORKER", "PROGRAM_MANAGER", "FINANCE"]


class Payment(BaseModel):
    payment_id: str
    amount: str = Field(description="Decimal USD string, e.g. '300.00'")
    amount_cents: int
    reference: str | None
    recorded_by: str = Field(description="staff_id that recorded the payment")
    recorded_at: str = Field(description="ISO-8601 UTC timestamp")


class AssistanceRequest(BaseModel):
    request_id: str
    participant_id: str
    participant_name: str
    fund_id: str
    fund_name: str
    purpose: Purpose
    description: str | None
    amount: str = Field(description="Decimal USD string, e.g. '300.00'")
    amount_cents: int
    currency: Literal["USD"] = "USD"
    status: RequestStatus
    created_by: str
    created_at: str
    client_request_id: str | None
    decided_by: str | None
    decided_at: str | None
    rejection_reason: str | None
    payment: Payment | None


class FundSummary(BaseModel):
    """available = allocation - committed - paid. pending_requested is informational (not reserved)."""

    fund_id: str
    name: str
    currency: Literal["USD"] = "USD"
    allocation: str
    allocation_cents: int
    committed: str = Field(description="Approved but not yet paid")
    committed_cents: int
    paid: str
    paid_cents: int
    available: str
    available_cents: int
    pending_requested: str = Field(description="Sum of PENDING requests; NOT reserved")
    pending_requested_cents: int


class Totals(BaseModel):
    allocation: str
    allocation_cents: int
    committed: str
    committed_cents: int
    paid: str
    paid_cents: int
    available: str
    available_cents: int
    pending_requested: str
    pending_requested_cents: int


class Participant(BaseModel):
    participant_id: str
    display_name: str
    active: bool


# ---- tool results ----

class WhoAmIResult(BaseModel):
    staff_id: str
    display_name: str
    role: Role
    nonprofit_id: str
    nonprofit_name: str
    permissions: list[str]


class ParticipantListResult(BaseModel):
    participants: list[Participant]


class FundListResult(BaseModel):
    funds: list[FundSummary]


class CreateRequestResult(BaseModel):
    request: AssistanceRequest
    replayed: bool = Field(description="True if an earlier request with the same client_request_id was returned")


class DecisionResult(BaseModel):
    request: AssistanceRequest
    fund: FundSummary


class PaymentResult(BaseModel):
    request: AssistanceRequest
    payment: Payment
    fund: FundSummary


class RequestResult(BaseModel):
    request: AssistanceRequest


class RequestListResult(BaseModel):
    requests: list[AssistanceRequest]


class FundingSummaryResult(BaseModel):
    nonprofit_id: str
    currency: Literal["USD"] = "USD"
    totals: Totals
    funds: list[FundSummary]
