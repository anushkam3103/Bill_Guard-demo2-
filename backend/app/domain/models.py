from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class InvoiceLine(BaseModel):
    description: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    amount: Decimal
    po_line_id: str | None = None
    tax_rate: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0.00")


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


class Variance(BaseModel):
    code: str
    description: str
    expected: Decimal | None = None
    actual: Decimal | None = None
    amount: Decimal = Decimal("0.00")
    severity: str


class PrebillResult(BaseModel):
    invoice_id: str
    decision: str
    severity: str
    explanation: str
    variances: list[Variance]
    draft_fix: str
    calculated_total: Decimal
    calculation_working: str
    confidence: float = Field(ge=0, le=1)
    independently_verified: bool


class ApprovalRequest(BaseModel):
    owner_email: str
    note: str | None = None
