"""Collections sweep: obtain an LLM assessment and independently verify it."""

import json
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from pydantic import Field, field_validator, model_validator

from agents.collections.checker import (
    CheckerInputError,
    InvoiceFacts,
    check_account_assessment,
    check_group_dso,
)
from agents.collections.llm_client import LLMError
from agents.collections.schemas import (
    AccountAssessment,
    ActionType,
    CheckStatus,
    Escalation,
    GroupDSO,
    SchemaError,
    StrictModel,
    parse_model,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You assess open customer receivables for a collections team.
Return one JSON object matching the requested schema exactly, with no extra
fields. Show the working for every figure. Do not invent source facts. The
application will independently verify your invoice ageing, balances, total,
and DSO, so follow these definitions exactly:
- days_overdue = as_of_date minus due_date, in whole days. It is zero or
  negative when the invoice is not yet due.
- ageing_bucket must be exactly one of: current (days_overdue is 0 or less),
  1-30, 31-60, 61-90, or 90+ (more than 90 days).
- amount_outstanding is copied from the source facts, rounded to 2 decimals.
- total_outstanding = the sum of every invoice amount_outstanding.
- dso_days = total_outstanding divided by credit_sales_365d, multiplied by 365,
  rounded to 2 decimals. If credit_sales_365d is 0 and total_outstanding is
  nonzero, DSO cannot be calculated; do not invent a value.
- Include every supplied invoice exactly once, and no other invoices.
For an AccountAssessment, risk_score is a whole number from 0 (low risk) to
100 (high risk), next_action must be one of no_action, reminder, firm_reminder,
escalation, call_task, or human_review, and confidence must be between 0 and 1.
Choose human_review if the facts are insufficient or uncertain, or if DSO
cannot be calculated. For a GroupDSO, return only the fields in its requested
schema; if DSO cannot be calculated, do not invent a value.
Never send messages or claim an invoice has been released or a customer
contacted."""

# The business owner should confirm this default before the sweep is deployed.
LOW_CONFIDENCE_THRESHOLD = 0.80


class JSONCompletionClient(Protocol):
    def complete_json(
        self, system_prompt: str, user_prompt: str, purpose: str = "unspecified"
    ) -> dict[str, Any]:
        """Return a parsed JSON object or raise an explicit client error."""


class SweepInvoice(StrictModel):
    """Authoritative open-invoice facts supplied to a daily sweep."""

    invoice_id: str = Field(min_length=1)
    due_date: date
    amount_outstanding: Decimal = Field(ge=0)

    @field_validator("amount_outstanding")
    @classmethod
    def amount_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("amount_outstanding must be finite")
        return value


class PaymentHistoryItem(StrictModel):
    """A synthetic historical payment fact used for risk assessment."""

    invoice_id: str = Field(min_length=1)
    payment_date: date
    days_to_pay: int = Field(ge=0)
    amount_paid: Decimal = Field(ge=0)

    @field_validator("amount_paid")
    @classmethod
    def amount_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("amount_paid must be finite")
        return value


class CustomerSweepRequest(StrictModel):
    """All source facts required for one customer's collections assessment."""

    customer_id: str = Field(min_length=1)
    region: str = Field(min_length=1)
    as_of_date: date
    invoices: list[SweepInvoice]
    credit_sales_365d: Decimal = Field(ge=0)
    historical_avg_days_to_pay: Decimal | None = Field(default=None, ge=0)
    payment_history: list[PaymentHistoryItem] = Field(default_factory=list)

    @field_validator("credit_sales_365d", "historical_avg_days_to_pay")
    @classmethod
    def sales_and_average_must_be_finite(
        cls, value: Decimal | None
    ) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("amount and average must be finite")
        return value

    @model_validator(mode="after")
    def invoice_ids_must_be_unique(self) -> "CustomerSweepRequest":
        invoice_ids = [invoice.invoice_id for invoice in self.invoices]
        if len(invoice_ids) != len(set(invoice_ids)):
            raise ValueError("invoices must not contain duplicate IDs")
        return self


class GroupInvoiceBalance(StrictModel):
    """Source balance for one invoice included in a customer group."""

    customer_id: str = Field(min_length=1)
    region: str = Field(min_length=1)
    invoice_id: str = Field(min_length=1)
    amount_outstanding: Decimal = Field(ge=0)

    @field_validator("amount_outstanding")
    @classmethod
    def amount_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("amount_outstanding must be finite")
        return value


class GroupSweepRequest(StrictModel):
    """Regional open invoices and sales used to calculate group DSO."""

    region: str = Field(min_length=1)
    as_of_date: date
    invoices: list[GroupInvoiceBalance]
    credit_sales_365d: Decimal = Field(ge=0)

    @field_validator("credit_sales_365d")
    @classmethod
    def sales_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("credit_sales_365d must be finite")
        return value

    @model_validator(mode="after")
    def invoice_ids_must_be_unique(self) -> "GroupSweepRequest":
        invoice_ids = [invoice.invoice_id for invoice in self.invoices]
        if len(invoice_ids) != len(set(invoice_ids)):
            raise ValueError("invoices must not contain duplicate IDs")
        if any(invoice.region != self.region for invoice in self.invoices):
            raise ValueError("every invoice must belong to the requested region")
        return self


@dataclass(frozen=True)
class SweepOutcome:
    """An assessment, or an explicit escalation when the assessment is unsafe."""

    assessment: AccountAssessment | None
    escalation: Escalation | None

    @property
    def needs_human_review(self) -> bool:
        return self.escalation is not None


@dataclass(frozen=True)
class GroupSweepOutcome:
    """Regional DSO assessment, or a reason it needs human review."""

    assessment: GroupDSO | None
    escalation_reason: str | None

    @property
    def needs_human_review(self) -> bool:
        return self.escalation_reason is not None


class CollectionsSweepAgent:
    """Generate an assessment but never send customer messages or release invoices."""

    def __init__(
        self,
        llm_client: JSONCompletionClient,
        confidence_threshold: float = LOW_CONFIDENCE_THRESHOLD,
    ) -> None:
        if not 0 <= confidence_threshold <= 1:
            raise ValueError("confidence_threshold must be between 0 and 1")
        self._llm_client = llm_client
        self._confidence_threshold = confidence_threshold

    def assess_customer(self, request: CustomerSweepRequest) -> SweepOutcome:
        """Assess one customer and route any uncertain or invalid result to a person."""
        try:
            raw_assessment = self._llm_client.complete_json(
                SYSTEM_PROMPT,
                self._build_user_prompt(request),
                purpose="collections_sweep",
            )
        except LLMError:
            # A failed model call must become visible work, not an empty success.
            logger.warning("collections_sweep_escalated reason=model_unavailable")
            return self._escalate(
                request, "Model assessment failed; human review is required."
            )

        try:
            assessment = parse_model(AccountAssessment, raw_assessment)
        except SchemaError as exc:
            logger.warning("collections_sweep_escalated reason=invalid_model_output")
            return self._escalate(
                request, f"Model assessment was invalid ({exc}); human review is required."
            )

        identity_issues = []
        # Reject cross-customer or stale model output before checking its figures.
        if assessment.customer_id != request.customer_id:
            identity_issues.append("customer_id_mismatch")
        if assessment.region != request.region:
            identity_issues.append("region_mismatch")
        if assessment.as_of_date != request.as_of_date:
            identity_issues.append("as_of_date_mismatch")

        if identity_issues:
            logger.warning("collections_sweep_escalated reason=source_identity_mismatch")
            failed = assessment.model_copy(
                update={
                    "next_action": ActionType.HUMAN_REVIEW,
                    "check_status": CheckStatus.FAILED,
                }
            )
            reason = "Assessment did not match source identity: " + ", ".join(identity_issues)
            return self._escalate(request, reason, failed)

        invoice_facts = {
            invoice.invoice_id: InvoiceFacts(
                due_date=invoice.due_date,
                amount_outstanding=invoice.amount_outstanding,
            )
            for invoice in request.invoices
        }
        try:
            check = check_account_assessment(
                assessment,
                invoice_facts,
                request.credit_sales_365d,
            )
        except (CheckerInputError, ArithmeticError) as exc:
            logger.warning("collections_sweep_escalated reason=check_input_invalid")
            failed = assessment.model_copy(
                update={
                    "next_action": ActionType.HUMAN_REVIEW,
                    "check_status": CheckStatus.FAILED,
                }
            )
            return self._escalate(
                request, f"Independent check could not be completed ({exc}).", failed
            )

        # Always use the independent result; never trust a status claimed by the model.
        assessment = assessment.model_copy(update={"check_status": check.status})
        if check.status == CheckStatus.FAILED:
            assessment = assessment.model_copy(
                update={"next_action": ActionType.HUMAN_REVIEW}
            )
            reason = "Independent check failed: " + ", ".join(check.issues)
            logger.warning("collections_sweep_escalated reason=check_failed")
            return self._escalate(request, reason, assessment)

        if assessment.confidence < self._confidence_threshold:
            assessment = assessment.model_copy(
                update={"next_action": ActionType.HUMAN_REVIEW}
            )
            reason = (
                f"Assessment confidence {assessment.confidence:.2f} is below "
                f"the review threshold {self._confidence_threshold:.2f}."
            )
            logger.info("collections_sweep_escalated reason=low_confidence")
            return self._escalate(request, reason, assessment)

        if assessment.next_action == ActionType.HUMAN_REVIEW:
            logger.info("collections_sweep_escalated reason=model_requested_review")
            return self._escalate(
                request, assessment.reason or "The model requested human review.", assessment
            )

        return SweepOutcome(assessment=assessment, escalation=None)

    def assess_group(self, request: GroupSweepRequest) -> GroupSweepOutcome:
        """Ask the model for regional DSO and verify it against invoice-level facts."""
        prompt = self._build_group_user_prompt(request)
        try:
            raw_assessment = self._llm_client.complete_json(
                SYSTEM_PROMPT,
                prompt,
                purpose="group_dso",
            )
        except LLMError:
            logger.warning("group_dso_escalated reason=model_unavailable")
            return self._escalate_group(
                request, "Model assessment failed; group DSO needs human review."
            )

        try:
            assessment = parse_model(GroupDSO, raw_assessment)
        except SchemaError as exc:
            logger.warning("group_dso_escalated reason=invalid_model_output")
            return self._escalate_group(
                request, f"Group DSO assessment was invalid ({exc})."
            )

        identity_issues = []
        if assessment.region != request.region:
            identity_issues.append("region_mismatch")
        if assessment.as_of_date != request.as_of_date:
            identity_issues.append("as_of_date_mismatch")
        if identity_issues:
            logger.warning("group_dso_escalated reason=source_identity_mismatch")
            failed = assessment.model_copy(update={"check_status": CheckStatus.FAILED})
            return self._escalate_group(
                request,
                "Group DSO assessment did not match source identity: "
                + ", ".join(identity_issues),
                failed,
            )

        source_invoice_balances = {
            invoice.invoice_id: invoice.amount_outstanding
            for invoice in request.invoices
        }
        try:
            check = check_group_dso(
                assessment,
                source_invoice_balances,
                request.credit_sales_365d,
            )
        except (CheckerInputError, ArithmeticError) as exc:
            logger.warning("group_dso_escalated reason=check_input_invalid")
            failed = assessment.model_copy(update={"check_status": CheckStatus.FAILED})
            return self._escalate_group(
                request, f"Independent group DSO check could not be completed ({exc}).", failed
            )

        # Use the independent check result rather than any status in model output.
        assessment = assessment.model_copy(update={"check_status": check.status})
        if check.status == CheckStatus.FAILED:
            logger.warning("group_dso_escalated reason=check_failed")
            return self._escalate_group(
                request,
                "Independent group DSO check failed: " + ", ".join(check.issues),
                assessment,
            )

        if assessment.confidence < self._confidence_threshold:
            logger.info("group_dso_escalated reason=low_confidence")
            return self._escalate_group(
                request,
                f"Group DSO confidence {assessment.confidence:.2f} is below "
                f"the review threshold {self._confidence_threshold:.2f}.",
                assessment,
            )

        return GroupSweepOutcome(assessment=assessment, escalation_reason=None)

    @staticmethod
    def _build_user_prompt(request: CustomerSweepRequest) -> str:
        source_facts = request.model_dump(mode="json")
        return (
            "Assess this customer's receivables. Return an AccountAssessment JSON "
            "object with customer_id, region, as_of_date, invoices (invoice_id, "
            "days_overdue, ageing_bucket, amount_outstanding), total_outstanding, "
            "dso_days, risk_score, next_action, reason, calculation_working, and "
            "confidence. Use action values no_action, reminder, firm_reminder, "
            "escalation, call_task, or human_review. Source facts:\n"
            + json.dumps(source_facts, separators=(",", ":"), sort_keys=True)
        )

    @staticmethod
    def _build_group_user_prompt(request: GroupSweepRequest) -> str:
        source_facts = request.model_dump(mode="json")
        return (
            "Calculate DSO for this customer group. Return one GroupDSO JSON object "
            "with region, as_of_date, total_outstanding, credit_sales_365d, dso_days, "
            "calculation_working, and confidence. Calculate total "
            "outstanding from the invoice balances and DSO as total outstanding "
            "divided by credit sales over 365 days, multiplied by 365. Show the "
            "working. Source facts:\n"
            + json.dumps(source_facts, separators=(",", ":"), sort_keys=True)
        )

    @staticmethod
    def _escalate(
        request: CustomerSweepRequest,
        reason: str,
        assessment: AccountAssessment | None = None,
    ) -> SweepOutcome:
        return SweepOutcome(
            assessment=assessment,
            escalation=Escalation(
                customer_id=request.customer_id,
                reason=reason,
                created_on=request.as_of_date,
            ),
        )

    @staticmethod
    def _escalate_group(
        request: GroupSweepRequest,
        reason: str,
        assessment: GroupDSO | None = None,
    ) -> GroupSweepOutcome:
        return GroupSweepOutcome(assessment=assessment, escalation_reason=reason)
