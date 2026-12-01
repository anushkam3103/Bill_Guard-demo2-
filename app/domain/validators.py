from decimal import ROUND_HALF_UP, Decimal

from app.domain.models import InvoiceEvidence, PrebillResult

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def independently_verify(
    result: PrebillResult, evidence: InvoiceEvidence, purchase_order_lines: list[dict]
) -> bool:
    expected = money(sum((line.quantity * line.unit_price for line in evidence.lines), Decimal(0)))
    if not evidence.contract_freight_included:
        expected = money(expected + evidence.freight)
    if money(result.calculated_total) != expected or not result.calculation_working.strip():
        return False

    expected_variances: dict[str, Decimal] = {}
    for line in evidence.lines:
        normalized = "".join(char for char in line.description.lower() if char.isalnum())
        purchase_line = next(
            (
                item for item in purchase_order_lines
                if "".join(char for char in item["description"].lower() if char.isalnum())
                == normalized
            ),
            None,
        )
        if purchase_line is None:
            return False
        po_quantity = Decimal(purchase_line["quantity"])
        po_price = Decimal(purchase_line["unit_price"])
        if line.quantity > po_quantity:
            expected_variances["quantity_overbilled"] = money(
                expected_variances.get("quantity_overbilled", Decimal(0))
                + (line.quantity - po_quantity) * po_price
            )
        if line.unit_price != po_price:
            expected_variances["price_mismatch"] = money(
                expected_variances.get("price_mismatch", Decimal(0))
                + (line.unit_price - po_price) * line.quantity
            )
    if evidence.contract_freight_included and evidence.freight > 0:
        expected_variances["freight_when_included"] = money(evidence.freight)
    total_variance = money(evidence.stated_total - expected)
    if total_variance:
        expected_variances["total_mismatch"] = total_variance

    numeric_codes = {
        "quantity_overbilled", "price_mismatch", "freight_when_included", "total_mismatch"
    }
    actual_variances = {
        code: money(
            sum((item.amount for item in result.variances if item.code == code), Decimal(0))
        )
        for code in numeric_codes
        if any(item.code == code for item in result.variances)
    }
    return all(
        code in actual_variances and actual_variances[code] == amount
        for code, amount in expected_variances.items()
    ) and all(code in expected_variances for code in actual_variances)


def validate_prebill_output(
    result: PrebillResult, evidence: InvoiceEvidence, purchase_order_lines: list[dict]
) -> PrebillResult:
    verified = independently_verify(result, evidence, purchase_order_lines)
    result.independently_verified = verified
    if not verified:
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
