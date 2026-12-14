import json
import re
from collections.abc import Callable
from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal

from openai import AzureOpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import get_foundry_settings
from app.domain.models import InvoiceEvidence, InvoiceLine, PrebillResult, Variance
from app.domain.validators import validate_prebill_output

LineVarianceCode = Literal[
    "quantity_overbilled",
    "price_mismatch",
    "tax_mismatch",
    "line_amount_mismatch",
]


class _LineVariance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: LineVarianceCode
    amount: Decimal


class _LineCalculation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_index: int = Field(ge=0)
    expected_tax: Decimal
    expected_line_amount: Decimal
    variances: list[_LineVariance]


class _LLMCalculation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calculated_total: Decimal
    calculation_working: str
    lines: list[_LineCalculation]
    total_mismatch: bool
    total_variance_amount: Decimal | None


class _MatchedLine(BaseModel):
    invoice_line: InvoiceLine
    po_quantity: Decimal
    po_unit_price: Decimal
    po_tax_rate: Decimal
    total_invoiced_quantity: Decimal
    quantity_check_required: bool


_SYSTEM_PROMPT = """You calculate invoice-to-purchase-order amounts using exact decimal
arithmetic. Return only one JSON object matching the requested schema. All input
numbers are decimal strings, never binary floating-point approximations.

For each line, expected_tax is invoice quantity times invoice unit price times
the PO tax rate, rounded to two decimal places using half-up rounding.
expected_line_amount is invoice quantity times invoice unit price plus the
invoice's stated tax amount, rounded to two decimals. The line's contribution
to calculated_total is invoice quantity times invoice unit price plus
expected_tax, rounded to two decimals. calculated_total is the sum of those
line contributions plus freight, rounded to two decimals.

Return a line variance only when applicable:
- quantity_overbilled: only when quantity_check_required is true and total
  invoiced quantity exceeds PO quantity; amount is the excess quantity times
  PO unit price, rounded to two decimals.
- price_mismatch: when invoice unit price differs from PO unit price; amount
  is (invoice unit price minus PO unit price) times invoice quantity.
- tax_mismatch: when invoice tax rate differs from PO tax rate or invoice tax
  amount differs from expected_tax; amount is invoice tax amount minus
  expected_tax.
- line_amount_mismatch: when invoice line amount differs from expected_line_amount;
  amount is invoice line amount minus expected_line_amount.

For total_mismatch, compare stated_total with calculated_total. If they differ,
set total_mismatch to true and total_variance_amount to stated_total minus
calculated_total, rounded to two decimals. Otherwise set it to false and use
null for total_variance_amount.

The JSON schema is: calculated_total (decimal string), calculation_working
(string), lines (one entry per input line, each with line_index, expected_tax,
expected_line_amount, and variances containing code and amount), total_mismatch
(boolean), and total_variance_amount (decimal string or null). Do not include
extra fields."""


@lru_cache(maxsize=1)
def _azure_openai_client() -> tuple[AzureOpenAI, str]:
    settings = get_foundry_settings()

    client = AzureOpenAI(
        azure_endpoint=settings.endpoint,
        api_key=settings.api_key,
        api_version=settings.api_version,
        timeout=30.0,
    )
    return client, settings.deployment


def _complete_with_azure(prompt: str) -> str:
    client, deployment = _azure_openai_client()
    response = client.chat.completions.create(
        model=deployment,
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("Azure OpenAI returned an empty invoice calculation.")
    return content


class PrebillAgent:
    """Runs invoice checks and delegates all monetary calculations to an LLM."""

    def __init__(self, llm_completion: Callable[[str], str] | None = None):
        self._llm_completion = llm_completion or _complete_with_azure

    def run(self, record: dict[str, Any]) -> PrebillResult:
        po = record.get("po")
        if not po:
            raise ValueError(f"Purchase order not found for invoice {record['invoice_id']}.")
        evidence = InvoiceEvidence(
            invoice_id=record["invoice_id"],
            customer_id=record["customer_id"],
            invoice_number=record["invoice_number"],
            invoice_date=record["invoice_date"],
            due_date=record["due_date"],
            currency=record.get("currency") or "USD",
            payment_terms=record.get("payment_terms") or po["terms"],
            lines=[InvoiceLine(**line) for line in record["lines"]],
            freight=Decimal(record["freight"]),
            stated_total=Decimal(record["stated_total"]),
            po_number=record["po_number"],
            shipment_id=record.get("shipment_id"),
            acceptance_id=record.get("acceptance_id"),
            acceptance_received=record["acceptance_received"],
            contract_freight_included=bool(po["freight_included"]),
        )
        if not po["lines"]:
            raise ValueError(f"Purchase order {po['po_number']} has no lines.")

        variances: list[Variance] = []
        matched_lines: list[_MatchedLine] = []
        quantity_check_seen: set[str] = set()
        for line in evidence.lines:
            candidate = next(
                (
                    item
                    for item in po["lines"]
                    if line.po_line_id and item.get("po_line_id") == line.po_line_id
                ),
                None,
            )
            if candidate is None:
                candidate = next(
                    (
                        item
                        for item in po["lines"]
                        if self._same_description(line.description, item["description"])
                    ),
                    None,
                )
            if candidate is None:
                variances.append(
                    Variance(
                        code="unmatched_line",
                        description=(
                            f"Invoice line '{line.description}' could not be matched to a PO line."
                        ),
                        severity="high",
                    )
                )
                continue

            po_line_id = candidate.get("po_line_id", candidate["description"])
            matched_lines.append(
                _MatchedLine(
                    invoice_line=line,
                    po_quantity=Decimal(candidate["quantity"]),
                    po_unit_price=Decimal(candidate["unit_price"]),
                    po_tax_rate=Decimal(candidate.get("tax_rate", line.tax_rate)),
                    total_invoiced_quantity=Decimal(
                        candidate.get("total_invoiced_quantity", line.quantity)
                    ),
                    quantity_check_required=po_line_id not in quantity_check_seen,
                )
            )
            quantity_check_seen.add(po_line_id)

        calculation = self._calculate(evidence, matched_lines)
        self._append_calculation_variances(variances, matched_lines, calculation)

        if evidence.contract_freight_included and evidence.freight > 0:
            variances.append(
                Variance(
                    code="freight_when_included",
                    description=(
                        "Freight was charged even though the purchase order includes freight."
                    ),
                    expected=Decimal("0.00"),
                    actual=evidence.freight,
                    amount=evidence.freight,
                    severity="medium",
                )
            )
        if evidence.payment_terms != po["terms"]:
            variances.append(
                Variance(
                    code="wrong_payment_terms",
                    description=(
                        f"Invoice terms '{evidence.payment_terms}' differ from PO terms "
                        f"'{po['terms']}'."
                    ),
                    severity="medium",
                )
            )
        acceptance = record.get("acceptance")
        if (
            not evidence.acceptance_received
            or not acceptance
            or not acceptance["signed"]
        ):
            variances.append(
                Variance(
                    code="missing_acceptance",
                    description="No signed acceptance certificate was found for this invoice.",
                    severity="high",
                )
            )
        if record.get("shipment") is None:
            variances.append(
                Variance(
                    code="missing_shipment",
                    description="No shipment record was found for this invoice.",
                    severity="high",
                )
            )
        if record.get("labels") and "duplicate_invoice" in record["labels"]:
            variances.append(
                Variance(
                    code="duplicate_invoice",
                    description="Invoice number appears more than once for the customer.",
                    severity="high",
                )
            )

        if calculation.total_mismatch:
            if calculation.total_variance_amount is None:
                raise RuntimeError("LLM omitted the amount for a total mismatch.")
            variances.append(
                Variance(
                    code="total_mismatch",
                    description=(
                        "The invoice stated total does not equal its line amounts and "
                        "applicable freight."
                    ),
                    expected=calculation.calculated_total,
                    actual=evidence.stated_total,
                    amount=calculation.total_variance_amount,
                    severity="high",
                )
            )

        passed = not variances
        codes = ", ".join(item.code.replace("_", " ") for item in variances)
        result = PrebillResult(
            invoice_id=evidence.invoice_id,
            decision="passed" if passed else "flagged",
            severity=(
                "none"
                if passed
                else "high"
                if any(item.severity == "high" for item in variances)
                else "medium"
            ),
            explanation=(
                "Invoice matches its PO, shipment, acceptance, and contract evidence."
                if passed
                else f"Review required: {codes}."
            ),
            variances=variances,
            draft_fix=(
                "No correction required."
                if passed
                else f"Draft a corrected invoice or PO-update request addressing: {codes}."
            ),
            calculated_total=calculation.calculated_total,
            calculation_working=calculation.calculation_working,
            confidence=0.99 if passed else 0.94,
            independently_verified=False,
        )
        return validate_prebill_output(result, evidence)

    def _calculate(
        self, evidence: InvoiceEvidence, matched_lines: list[_MatchedLine]
    ) -> _LLMCalculation:
        payload: dict[str, object] = {
            "currency": evidence.currency,
            "freight": str(evidence.freight),
            "stated_total": str(evidence.stated_total),
            "lines": [
                {
                    "line_index": index,
                    "quantity": str(item.invoice_line.quantity),
                    "invoice_unit_price": str(item.invoice_line.unit_price),
                    "invoice_tax_rate": str(item.invoice_line.tax_rate),
                    "invoice_tax_amount": str(item.invoice_line.tax_amount),
                    "invoice_line_amount": str(item.invoice_line.amount),
                    "po_quantity": str(item.po_quantity),
                    "total_invoiced_quantity": str(item.total_invoiced_quantity),
                    "po_unit_price": str(item.po_unit_price),
                    "po_tax_rate": str(item.po_tax_rate),
                    "quantity_check_required": item.quantity_check_required,
                }
                for index, item in enumerate(matched_lines)
            ],
        }
        content = self._llm_completion(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
        )
        try:
            calculation = _LLMCalculation.model_validate_json(content)
        except ValidationError as error:
            raise RuntimeError(
                "LLM returned an invalid invoice calculation response."
            ) from error

        line_indices = [line.line_index for line in calculation.lines]
        if (
            len(line_indices) != len(set(line_indices))
            or set(line_indices) != set(range(len(matched_lines)))
        ):
            raise RuntimeError("LLM calculation did not return exactly one result per line.")
        if calculation.total_mismatch != (
            calculation.total_variance_amount is not None
        ):
            raise RuntimeError("LLM returned inconsistent total-mismatch fields.")
        for line_result in calculation.lines:
            codes = [item.code for item in line_result.variances]
            if len(codes) != len(set(codes)):
                raise RuntimeError("LLM returned duplicate variance codes for a line.")
            if (
                "quantity_overbilled" in codes
                and not matched_lines[line_result.line_index].quantity_check_required
            ):
                raise RuntimeError("LLM returned an unrequested quantity-overbill check.")
        if not calculation.calculation_working.strip():
            raise RuntimeError("LLM returned no calculation working.")
        return calculation

    @staticmethod
    def _append_calculation_variances(
        variances: list[Variance],
        matched_lines: list[_MatchedLine],
        calculation: _LLMCalculation,
    ) -> None:
        for line_result in calculation.lines:
            matched = matched_lines[line_result.line_index]
            line = matched.invoice_line
            for item in line_result.variances:
                if item.code == "quantity_overbilled":
                    expected = matched.po_quantity
                    actual = matched.total_invoiced_quantity
                    description = (
                        f"Total invoiced quantity {actual} is above PO quantity {expected}."
                    )
                elif item.code == "price_mismatch":
                    expected = matched.po_unit_price
                    actual = line.unit_price
                    description = (
                        f"Invoice unit price {actual} differs from PO price {expected}."
                    )
                elif item.code == "tax_mismatch":
                    expected = line_result.expected_tax
                    actual = line.tax_amount
                    description = (
                        f"Invoice tax {actual} does not match the PO tax rate "
                        f"of {matched.po_tax_rate}."
                    )
                else:
                    expected = line_result.expected_line_amount
                    actual = line.amount
                    description = (
                        f"Invoice line amount {actual} does not equal its subtotal plus tax."
                    )
                variances.append(
                    Variance(
                        code=item.code,
                        description=description,
                        expected=expected,
                        actual=actual,
                        amount=item.amount,
                        severity="high",
                    )
                )

    @staticmethod
    def _same_description(left: str, right: str) -> bool:
        def normalize(value: str) -> str:
            return re.sub(r"[^a-z0-9]", "", value.lower())

        return normalize(left) == normalize(right)
