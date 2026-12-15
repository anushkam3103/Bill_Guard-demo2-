from pydantic import BaseModel

from agents.prebill.models import InvoiceEvidence, InvoiceLine, PrebillResult, Variance


class ApprovalRequest(BaseModel):
    owner_email: str
    note: str | None = None
