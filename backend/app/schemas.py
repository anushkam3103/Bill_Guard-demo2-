from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Generic, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.domain.models import ApprovalRequest, InvoiceLine

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    limit: int
    offset: int
    count: int


class CustomerResponse(BaseModel):
    customer_id: str
    customer_name: str
    region: str
    city: str
    country: str
    currency: str
    historical_avg_days_to_pay: int


class CustomerWrite(BaseModel):
    customer_name: str = Field(min_length=1, max_length=256)
    region: str = Field(min_length=1, max_length=64)
    city: str = Field(min_length=1, max_length=128)
    country: str = Field(min_length=1, max_length=128)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    historical_avg_days_to_pay: int = Field(ge=0, le=3650)


class CustomerCreate(CustomerWrite):
    customer_id: str = Field(min_length=1, max_length=64)


class PurchaseOrderResponse(BaseModel):
    po_number: str
    customer_id: str
    terms: str
    lines: list[dict[str, str]]
    freight_included: bool


class PurchaseOrderLineInput(BaseModel):
    po_line_id: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=256)
    quantity: Decimal = Field(gt=0)
    unit: str = Field(min_length=1, max_length=32)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(default=Decimal("0"), ge=0)


class PurchaseOrderWrite(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    terms: str = Field(min_length=1, max_length=128)
    lines: list[PurchaseOrderLineInput] = Field(min_length=1)
    freight_included: bool = False


class PurchaseOrderCreate(PurchaseOrderWrite):
    po_number: str = Field(min_length=1, max_length=64)


class InvoiceLineInput(BaseModel):
    description: str = Field(min_length=1, max_length=256)
    quantity: Decimal = Field(gt=0)
    unit: str = Field(min_length=1, max_length=32)
    unit_price: Decimal = Field(ge=0)
    amount: Decimal = Field(ge=0)
    po_line_id: str | None = Field(default=None, max_length=64)
    tax_rate: Decimal = Field(default=Decimal("0"), ge=0)
    tax_amount: Decimal = Field(default=Decimal("0.00"), ge=0)


class InvoiceCreate(BaseModel):
    invoice_id: str = Field(min_length=1, max_length=64)
    customer_id: str = Field(min_length=1, max_length=64)
    invoice_number: str = Field(min_length=1, max_length=128)
    invoice_date: date
    due_date: date
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    payment_terms: str = Field(min_length=1, max_length=128)
    po_number: str = Field(min_length=1, max_length=64)
    lines: list[InvoiceLineInput] = Field(min_length=1)
    freight: Decimal = Field(ge=0)
    stated_total: Decimal = Field(ge=0)
    shipment_id: str | None = None
    acceptance_id: str | None = None
    acceptance_received: bool = False

    @model_validator(mode="after")
    def due_date_must_not_precede_invoice_date(self) -> InvoiceCreate:
        if self.due_date < self.invoice_date:
            raise ValueError("due_date must be on or after invoice_date.")
        return self


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    invoice_id: str
    customer_id: str
    invoice_number: str
    invoice_date: date
    due_date: date
    currency: str
    payment_terms: str
    po_number: str
    lines: list[InvoiceLine]
    freight: Decimal
    stated_total: Decimal
    status: str | None = None


class InvoiceSummary(BaseModel):
    invoice_id: str
    customer_id: str
    invoice_number: str
    invoice_date: date
    due_date: date
    currency: str
    po_number: str
    status: str


class PaymentCreate(BaseModel):
    payment_id: str | None = Field(default=None, max_length=64)
    invoice_id: str = Field(min_length=1, max_length=64)
    amount: Decimal = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    paid_at: datetime
    method: str | None = Field(default=None, max_length=64)
    reference: str | None = Field(default=None, max_length=128)
    status: Literal["received", "pending", "reversed"] = "received"

    @field_validator("paid_at")
    @classmethod
    def paid_at_must_include_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("paid_at must include a timezone.")
        return value


class PaymentResponse(BaseModel):
    payment_id: str
    invoice_id: str
    amount: Decimal
    currency: str
    paid_at: datetime
    method: str | None
    reference: str | None
    status: str
    created_at: datetime


class CollectionActivityCreate(BaseModel):
    invoice_id: str = Field(min_length=1, max_length=64)
    activity_type: Literal["email", "call", "letter", "promise_to_pay", "dispute"]
    status: Literal["scheduled", "completed", "cancelled"] = "scheduled"
    scheduled_at: datetime | None = None
    outcome: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("scheduled_at")
    @classmethod
    def scheduled_at_must_include_timezone(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("scheduled_at must include a timezone.")
        return value


class CollectionActivityUpdate(BaseModel):
    status: Literal["scheduled", "completed", "cancelled"] | None = None
    scheduled_at: datetime | None = None
    outcome: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("scheduled_at")
    @classmethod
    def updated_schedule_must_include_timezone(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("scheduled_at must include a timezone.")
        return value


class CollectionActivityResponse(BaseModel):
    activity_id: str
    invoice_id: str
    activity_type: str
    status: str
    scheduled_at: datetime | None
    outcome: str | None
    notes: str | None
    created_by: str
    created_at: datetime


class ValidationResultResponse(BaseModel):
    validation_id: str
    invoice_id: str
    decision: str
    result: dict[str, object]
    created_at: datetime


class ApprovalCreate(ApprovalRequest):
    invoice_id: str = Field(min_length=1, max_length=64)
    owner_email: str | None = Field(default=None, max_length=320)


class ApprovalResponse(BaseModel):
    approval_id: str
    invoice_id: str
    owner_email: str
    note: str | None
    created_at: datetime


class PrincipalResponse(BaseModel):
    kind: str
    subject: str
    identity: str
    roles: list[str]
    scopes: list[str]
    capabilities: list[str]
