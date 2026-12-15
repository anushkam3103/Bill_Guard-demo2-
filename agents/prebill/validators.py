"""Independent arithmetic checks applied to model-generated Pre-Bill results."""

from decimal import ROUND_HALF_UP, Decimal

from .models import InvoiceEvidence, PrebillResult

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def independently_verify(
    result: PrebillResult,
    evidence: InvoiceEvidence,
    purchase_order_lines: list[dict],
) -> bool:
    expected_variances: dict[str, Decimal] = {}
    expected = Decimal(0)
    quantity_checked: set[str] = set()
    for line in evidence.lines:
        normalized = "".join(char for char in line.description.lower() if char.isalnum())
        purchase_line = next(
            (
                item
                for item in purchase_order_lines
                if (line.po_line_id and item.get("po_line_id") == line.po_line_id)
                or (
                    not line.po_line_id
                    and "".join(
                        char for char in item["description"].lower() if char.isalnum()
                    )
                    == normalized
                )
            ),
            None,
        )
        if purchase_line is None:
            return False

        quantity = Decimal(purchase_line["quantity"])
        price = Decimal(purchase_line["unit_price"])
        tax_rate = Decimal(purchase_line.get("tax_rate", line.tax_rate))
        expected_tax = money(line.quantity * line.unit_price * tax_rate)
        expected_line_total = money(line.quantity * line.unit_price + expected_tax)
        expected += expected_line_total

        po_line_id = purchase_line.get("po_line_id", purchase_line["description"])
        invoiced_quantity = Decimal(
            purchase_line.get("total_invoiced_quantity", line.quantity)
        )
        if po_line_id not in quantity_checked and invoiced_quantity > quantity:
            quantity_checked.add(po_line_id)
            expected_variances["quantity_overbilled"] = money(
                expected_variances.get("quantity_overbilled", Decimal(0))
                + (invoiced_quantity - quantity) * price
            )
        if line.unit_price != price:
            expected_variances["price_mismatch"] = money(
                expected_variances.get("price_mismatch", Decimal(0))
                + (line.unit_price - price) * line.quantity
            )
        if line.tax_rate != tax_rate or line.tax_amount != expected_tax:
            expected_variances["tax_mismatch"] = money(
                expected_variances.get("tax_mismatch", Decimal(0))
                + line.tax_amount
                - expected_tax
            )
        expected_actual_line_total = money(
            line.quantity * line.unit_price + line.tax_amount
        )
        if line.amount != expected_actual_line_total:
            expected_variances["line_amount_mismatch"] = money(
                expected_variances.get("line_amount_mismatch", Decimal(0))
                + line.amount
                - expected_actual_line_total
            )

    expected += evidence.freight
    expected = money(expected)
    if money(result.calculated_total) != expected or not result.calculation_working.strip():
        return False

    if evidence.contract_freight_included and evidence.freight > 0:
        expected_variances["freight_when_included"] = money(evidence.freight)
    total_variance = money(evidence.stated_total - expected)
    if total_variance:
        expected_variances["total_mismatch"] = total_variance

    numeric_codes = {
        "quantity_overbilled",
        "price_mismatch",
        "freight_when_included",
        "tax_mismatch",
        "line_amount_mismatch",
        "total_mismatch",
    }
    actual_variances = {
        code: money(
            sum(
                (item.amount for item in result.variances if item.code == code),
                Decimal(0),
            )
        )
        for code in numeric_codes
        if any(item.code == code for item in result.variances)
    }
    return all(
        code in actual_variances and actual_variances[code] == amount
        for code, amount in expected_variances.items()
    ) and all(code in expected_variances for code in actual_variances)


def validate_prebill_output(
    result: PrebillResult,
    evidence: InvoiceEvidence,
    purchase_order_lines: list[dict],
) -> PrebillResult:
    result.independently_verified = independently_verify(
        result,
        evidence,
        purchase_order_lines,
    )
    if not result.independently_verified:
        result.decision = "flagged"
        result.severity = "high"
        result.confidence = min(result.confidence, 0.5)
        result.explanation = (
            f"{result.explanation} The agent's figures failed independent verification; "
            "owner review is required."
        )
        result.draft_fix = (
            f"{result.draft_fix} Do not release until an owner reviews all calculations."
        )
    if not evidence.acceptance_received:
        result.decision = "flagged"
        result.severity = "high"
    return result
