"""Data shapes for the Collections module (Stages 2 and 3).

Think of these as strict forms. Anything coming from the model has to fit the
form before the rest of the system is allowed to use it.
"""

import os
from datetime import date
from decimal import Decimal
from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)


class SchemaError(Exception):
    """Data did not fit the form. The message is safe to log (no values in it)."""


class ActionType(str, Enum):
    """Next step the agent may choose for an account."""

    NO_ACTION = "no_action"
    REMINDER = "reminder"
    FIRM_REMINDER = "firm_reminder"
    ESCALATION = "escalation"
    CALL_TASK = "call_task"
    HUMAN_REVIEW = "human_review"  # used when the checker disagrees or confidence is low


class ReplyCategory(str, Enum):
    """What a customer reply is about."""

    DISPUTE = "dispute"
    PROMISE_TO_PAY = "promise_to_pay"
    ALREADY_PAID = "already_paid"
    QUERY = "query"


class AgeingBucket(str, Enum):
    """The only bucket names we accept, so a typo can't slip through."""

    CURRENT = "current"
    DAYS_1_30 = "1-30"
    DAYS_31_60 = "31-60"
    DAYS_61_90 = "61-90"
    OVER_90 = "90+"


class CheckStatus(str, Enum):
    """Did the model's figures pass the independent check?"""

    NOT_CHECKED = "not_checked"  # the safe starting point
    VERIFIED = "verified"
    FAILED = "failed"


class DraftStatus(str, Enum):
    """Where an email draft is in the approval process."""

    PENDING = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    SENT = "sent"


class StrictModel(BaseModel):
    """Shared rule: unknown fields are an error, not something to ignore."""

    model_config = ConfigDict(extra="forbid")


class InvoiceAgeing(StrictModel):
    """Ageing result for one open invoice."""

    invoice_id: str
    days_overdue: int  # negative means it is not due yet
    ageing_bucket: AgeingBucket
    amount_outstanding: Decimal = Field(ge=0)


class AccountAssessment(StrictModel):
    """Sweep output for one customer."""

    customer_id: str
    region: str = ""  # our "customer group"
    as_of_date: date
    invoices: list[InvoiceAgeing]
    total_outstanding: Decimal = Field(ge=0)
    dso_days: Decimal = Field(ge=0)
    risk_score: int = Field(ge=0, le=100)
    next_action: ActionType
    reason: str
    calculation_working: str = Field(min_length=1)  # the brief says: show the working
    confidence: float = Field(ge=0, le=1)  # low confidence goes to human review
    check_status: CheckStatus = CheckStatus.NOT_CHECKED


class GroupDSO(StrictModel):
    """DSO for a whole customer group (region)."""

    region: str
    as_of_date: date
    total_outstanding: Decimal = Field(ge=0)
    credit_sales_365d: Decimal = Field(ge=0)
    dso_days: Decimal = Field(ge=0)
    calculation_working: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    check_status: CheckStatus = CheckStatus.NOT_CHECKED


class ReplyClassification(StrictModel):
    """Result of reading one customer reply."""

    reply_id: str
    customer_id: str
    invoice_id: str = ""
    category: ReplyCategory
    promised_date: date | None = None  # only for promise_to_pay
    summary: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def date_matches_category(self):
        # A promise without a date can't be followed up, and a date on any
        # other reply means the model got confused.
        is_promise = self.category == ReplyCategory.PROMISE_TO_PAY
        if is_promise and self.promised_date is None:
            raise ValueError("a promise_to_pay needs a promised_date")
        if not is_promise and self.promised_date is not None:
            raise ValueError("promised_date is only allowed for promise_to_pay")
        return self


class DraftMessage(StrictModel):
    """Email draft waiting for the owner. Frozen so nobody can quietly flip it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    customer_id: str
    invoice_ids: list[str] = Field(min_length=1)
    tone: str
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)
    to_email: str
    action: ActionType | None = None
    source_id: str = ""
    review_reason: str = ""
    status: DraftStatus = DraftStatus.PENDING
    decided_by: str = ""  # name of the owner who approved or rejected

    @field_validator("to_email")
    @classmethod
    def only_test_inbox(cls, value):
        return validate_test_inbox_address(value)

    @model_validator(mode="after")
    def decision_needs_a_name(self):
        if self.status != DraftStatus.PENDING and not self.decided_by.strip():
            raise ValueError("approving or rejecting needs the owner's name")
        if self.action in {
            ActionType.NO_ACTION,
            ActionType.CALL_TASK,
            ActionType.HUMAN_REVIEW,
        }:
            raise ValueError("draft action must be a customer message action")
        return self


class CustomerState(StrictModel):
    """What we remember about a customer between runs."""

    customer_id: str
    steps_taken: list[str] = Field(default_factory=list)  # e.g. "INV-0001:reminder"
    last_action: ActionType | None = None
    last_action_date: date | None = None
    promise_date: date | None = None
    promise_invoice_id: str = ""  # which invoice the promise was about
    dispute_open: bool = False  # while True, no reminders are sent
    disputed_invoice_ids: list[str] = Field(default_factory=list)  # back to pre-bill
    processed_reply_ids: list[str] = Field(default_factory=list)


class Escalation(StrictModel):
    """Something a person has to look at, always with the reason."""

    customer_id: str
    reason: str = Field(min_length=1)
    created_on: date
    invoice_id: str = ""


def validate_test_inbox_address(value: str) -> str:
    """Normalize an address and ensure it targets the configured test inbox."""
    configured = os.environ.get(
        "COLLECTIONS_TEST_INBOX", "billguard.test@example.com"
    )

    def split_address(address: str) -> tuple[str, str] | None:
        normalized = address.strip().lower()
        if normalized.count("@") != 1:
            return None
        local, domain = normalized.split("@")
        if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
            return None
        return local, domain

    allowed = split_address(configured)
    if allowed is None:
        raise ValueError("COLLECTIONS_TEST_INBOX must be a valid email address")
    candidate = split_address(value)
    if (
        candidate is None
        or candidate[1] != allowed[1]
        or candidate[0].split("+", 1)[0] != allowed[0].split("+", 1)[0]
    ):
        raise ValueError("to_email is not the team test inbox")
    return value.strip()


def parse_model(model_class, data):
    """Fit data into one of the forms above, or raise a clean SchemaError."""
    try:
        return model_class.model_validate(data)
    except ValidationError as exc:
        # Report which fields failed, never what was in them.
        fields = sorted({".".join(map(str, e["loc"])) or "record" for e in exc.errors()})
        raise SchemaError(
            f"{model_class.__name__} is invalid: {', '.join(fields)}"
        ) from None
