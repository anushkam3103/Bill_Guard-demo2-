from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


# use these values as the explicit stages an invoice can move through.
class InvoiceStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FLAGGED = "flagged"
    NEEDS_REVIEW = "needs_review"
    RELEASED = "released"


# group all reply classifications under one set of allowed values.
class ReplyKind(StrEnum):
    DISPUTE = "dispute"
    PROMISE_TO_PAY = "promise_to_pay"
    ALREADY_PAID = "already_paid"
    QUERY = "query"
    UNKNOWN = "unknown"


# store one invoice line with decimal amounts instead of floating-point values.
class InvoiceLine(BaseModel):
    description: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    amount: Decimal


# keep the invoice and the supporting evidence needed for independent validation.
class InvoiceEvidence(BaseModel):
    invoice_id: str
    customer_id: str
    invoice_number: str
    invoice_date: date
    due_date: date
    currency: str = "USD"
    payment_terms: str
    lines: list[InvoiceLine]
    freight: Decimal = Decimal("0.00")
    stated_total: Decimal
    po_number: str
    shipment_id: str | None = None
    acceptance_id: str | None = None
    acceptance_received: bool = True
    contract_freight_included: bool = False


# describe one found discrepancy, including its expected and actual values.
class Variance(BaseModel):
    code: str
    description: str
    expected: Decimal | None = None
    actual: Decimal | None = None
    amount: Decimal = Decimal("0.00")
    severity: str


class EvidenceCheck(BaseModel):
    document: str
    status: Literal["matched", "present", "missing", "mismatch", "needs_review"]
    detail: str


# keep the agent decision, its explanation, and the checks behind it in a typed result.
class PrebillResult(BaseModel):
    invoice_id: str
    decision: Literal["passed", "flagged", "needs_review"]
    severity: str
    explanation: str
    variances: list[Variance]
    draft_fix: str
    calculated_total: Decimal
    calculation_working: str
    confidence: float = Field(ge=0, le=1)
    independently_verified: bool
    evidence_checks: list[EvidenceCheck] = Field(default_factory=list)


# represent one collection action that still needs owner approval.
class CollectionDraft(BaseModel):
    draft_id: str
    customer_id: str
    invoice_id: str
    action: str
    risk_score: float = Field(ge=0, le=1)
    days_overdue: int
    ageing_bucket: str
    dso_days: int
    message: str
    risk_rationale: str = ""
    calculation_working: str = ""
    status: str = "pending_approval"


# keep the reply text and metadata in a structure the agents can use.
class CustomerReply(BaseModel):
    reply_id: str
    customer_id: str
    invoice_id: str
    text: str
    received_at: datetime


# store how a reply was classified and what should happen next.
class ReplyResult(BaseModel):
    reply_id: str
    classification: ReplyKind
    promise_date: date | None = None
    explanation: str
    next_action: str
    confidence: float = Field(ge=0, le=1)
