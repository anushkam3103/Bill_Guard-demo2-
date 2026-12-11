"""Data shapes for the Collections module (Stages 2 and 3)."""
 
from datetime import date
from decimal import Decimal
from enum import Enum
 
from pydantic import BaseModel, Field
 
 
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
 
 
class InvoiceAgeing(BaseModel):
    """Ageing result for one overdue invoice."""
 
    invoice_id: str
    days_overdue: int
    ageing_bucket: str  # current, 1-30, 31-60, 61-90, 90+
    amount_outstanding: Decimal
 
 
class AccountAssessment(BaseModel):
    """Sweep output for one customer."""
 
    customer_id: str
    as_of_date: date
    invoices: list[InvoiceAgeing]
    total_outstanding: Decimal
    dso_days: Decimal  # outstanding / last-365-day sales * 365
    risk_score: int = Field(ge=0, le=100)
    next_action: ActionType
    reason: str
    calculation_working: str  # the model's step-by-step maths, required by the brief
    confidence: float = Field(ge=0, le=1)  # low confidence goes to human review
 
 
class ReplyClassification(BaseModel):
    """Result of reading one customer reply."""
 
    reply_id: str
    customer_id: str
    category: ReplyCategory
    promised_date: date | None = None  # only set for promise_to_pay
    summary: str
    confidence: float = Field(ge=0, le=1)
 
 
class DraftMessage(BaseModel):
    """Email draft waiting for the owner's approval."""
 
    customer_id: str
    invoice_ids: list[str]
    tone: str
    subject: str
    body: str
    to_email: str  # test inboxes only
    status: str = "pending_approval"  # only the owner can approve or reject
 
 
class CustomerState(BaseModel):
    """What we remember about a customer between runs."""
 
    customer_id: str
    steps_taken: list[str] = []
    last_action: ActionType | None = None
    last_action_date: date | None = None
    promise_date: date | None = None
    dispute_open: bool = False  # while True, no reminders are sent