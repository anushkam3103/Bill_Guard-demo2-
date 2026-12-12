"""Independent arithmetic checks for model-generated collections assessments."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Mapping

from agents.collections.schemas import (
    AccountAssessment,
    AgeingBucket,
    CheckStatus,
    GroupDSO,
    InvoiceAgeing,
)

# Monetary figures are compared to the cent, matching the required variance accuracy.
CENT = Decimal("0.01")
DAYS_PER_YEAR = Decimal("365")


@dataclass(frozen=True)
class InvoiceFacts:
    """Source-of-truth fields used to verify one model-reported open invoice."""

    due_date: date
    amount_outstanding: Decimal


@dataclass(frozen=True)
class CheckResult:
    """Result of an independent check; issues are safe, actionable field labels."""

    status: CheckStatus
    issues: tuple[str, ...] = ()


class CheckerInputError(ValueError):
    """Required source data is missing or invalid, so a check cannot be trusted."""


def _validate_nonnegative_amount(value: Decimal, field: str) -> None:
    if not value.is_finite() or value < 0:
        raise CheckerInputError(f"{field} must be a finite, non-negative amount")


def _ageing_bucket(days_overdue: int) -> AgeingBucket:
    # A payment due today is still current; overdue ageing starts the next day.
    if days_overdue <= 0:
        return AgeingBucket.CURRENT
    if days_overdue <= 30:
        return AgeingBucket.DAYS_1_30
    if days_overdue <= 60:
        return AgeingBucket.DAYS_31_60
    if days_overdue <= 90:
        return AgeingBucket.DAYS_61_90
    return AgeingBucket.OVER_90


def _check_invoice(
    reported: InvoiceAgeing,
    facts: InvoiceFacts,
    as_of_date: date,
) -> list[str]:
    _validate_nonnegative_amount(
        facts.amount_outstanding, f"source balance for {reported.invoice_id}"
    )
    issues = []
    expected_days = (as_of_date - facts.due_date).days
    if reported.days_overdue != expected_days:
        issues.append(f"{reported.invoice_id}:days_overdue")
    if reported.ageing_bucket != _ageing_bucket(expected_days):
        issues.append(f"{reported.invoice_id}:ageing_bucket")
    if abs(reported.amount_outstanding - facts.amount_outstanding) > CENT:
        issues.append(f"{reported.invoice_id}:amount_outstanding")
    return issues


def _expected_dso(total_outstanding: Decimal, credit_sales_365d: Decimal) -> Decimal | None:
    _validate_nonnegative_amount(total_outstanding, "source total outstanding")
    _validate_nonnegative_amount(credit_sales_365d, "credit sales over 365 days")
    if credit_sales_365d == 0:
        # A non-zero balance with no sales has no meaningful DSO denominator.
        return Decimal(0) if total_outstanding == 0 else None
    return total_outstanding * DAYS_PER_YEAR / credit_sales_365d


def check_account_assessment(
    assessment: AccountAssessment,
    invoice_facts: Mapping[str, InvoiceFacts],
    credit_sales_365d: Decimal,
) -> CheckResult:
    """Verify invoice coverage, ageing, balances, account total and DSO.

    The model's calculation is not replaced: this independently recomputes its
    figures from source facts and returns a failed check for any disagreement.
    """
    source_ids = set(invoice_facts)
    reported_ids = [invoice.invoice_id for invoice in assessment.invoices]
    reported_id_set = set(reported_ids)
    issues = []

    if len(reported_ids) != len(reported_id_set):
        issues.append("duplicate_invoice_id")
    if source_ids - reported_id_set:
        issues.append("missing_invoice")
    if reported_id_set - source_ids:
        issues.append("unknown_invoice")

    for invoice_id, facts in invoice_facts.items():
        _validate_nonnegative_amount(
            facts.amount_outstanding, f"source balance for {invoice_id}"
        )

    for invoice in assessment.invoices:
        facts = invoice_facts.get(invoice.invoice_id)
        if facts is not None:
            issues.extend(_check_invoice(invoice, facts, assessment.as_of_date))

    _validate_nonnegative_amount(credit_sales_365d, "credit sales over 365 days")
    source_total = sum(
        (facts.amount_outstanding for facts in invoice_facts.values()),
        start=Decimal(0),
    )
    _validate_nonnegative_amount(source_total, "source total outstanding")
    if abs(assessment.total_outstanding - source_total) > CENT:
        issues.append("total_outstanding")

    expected_dso = _expected_dso(source_total, credit_sales_365d)
    if expected_dso is None:
        issues.append("dso_unverifiable_zero_credit_sales")
    elif abs(assessment.dso_days - expected_dso) > CENT:
        issues.append("dso_days")

    return CheckResult(
        status=CheckStatus.FAILED if issues else CheckStatus.VERIFIED,
        issues=tuple(issues),
    )


def check_group_dso(
    assessment: GroupDSO,
    source_invoice_balances: Mapping[str, Decimal],
    source_credit_sales_365d: Decimal,
) -> CheckResult:
    """Recalculate regional totals and DSO from invoice balances and source sales."""
    for invoice_id, amount in source_invoice_balances.items():
        _validate_nonnegative_amount(amount, f"source balance for {invoice_id}")
    _validate_nonnegative_amount(source_credit_sales_365d, "source credit sales over 365 days")
    _validate_nonnegative_amount(assessment.total_outstanding, "reported total outstanding")
    _validate_nonnegative_amount(assessment.credit_sales_365d, "reported credit sales")
    _validate_nonnegative_amount(assessment.dso_days, "reported DSO")

    source_total_outstanding = sum(
        source_invoice_balances.values(), start=Decimal(0)
    )
    issues = []
    if abs(assessment.total_outstanding - source_total_outstanding) > CENT:
        issues.append("total_outstanding")
    if abs(assessment.credit_sales_365d - source_credit_sales_365d) > CENT:
        issues.append("credit_sales_365d")

    expected_dso = _expected_dso(
        source_total_outstanding, source_credit_sales_365d
    )
    if expected_dso is None:
        issues.append("dso_unverifiable_zero_credit_sales")
    elif abs(assessment.dso_days - expected_dso) > CENT:
        issues.append("dso_days")

    return CheckResult(
        status=CheckStatus.FAILED if issues else CheckStatus.VERIFIED,
        issues=tuple(issues),
    )
