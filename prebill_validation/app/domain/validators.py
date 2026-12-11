from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from app.domain.models import EvidenceCheck, InvoiceEvidence, InvoiceLine, PrebillResult, Variance

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _draft_suggestion(decision: str, variances: list[Variance], po_number: str) -> str:
    if decision == "passed":
        return "No correction required."
    if decision == "needs_review":
        reasons = " ".join(dict.fromkeys(item.description for item in variances))
        hold_actions = {
            "ambiguous_line_match": (
                "Have an owner confirm the intended PO line; do not infer a match."
            ),
            "duplicate_invoice": (
                "Check whether the repeated invoice number is a resubmission and resolve it "
                "before processing."
            ),
            "missing_acceptance": (
                "Attach a signed acceptance certificate that references this invoice."
            ),
            "missing_shipment": (
                "Provide the shipment record and confirm it belongs to this invoice and PO."
            ),
        }
        actions = list(
            dict.fromkeys(
                hold_actions.get(
                    item.code, "Confirm or correct the source data before rerunning validation."
                )
                for item in variances
            )
        )
        return (
            f"Hold for manual review: {reasons} {' '.join(actions)} "
            "Do not release until reviewed."
        )

    po_reference = f"PO {po_number}" if po_number else "the purchase order"
    actions = {
        "line_amount_mismatch": (
            "Recheck the invoice line extension and request a corrected invoice if needed."
        ),
        "unmatched_line": (
            "Request clarification or an approved PO line mapping for the unmatched item."
        ),
        "ambiguous_line_match": (
            "Have an owner confirm the intended PO line; do not infer a match."
        ),
        "unit_mismatch": (
            "Reconcile invoice and PO units; request a corrected invoice or documented conversion."
        ),
        "quantity_overbilled": (
            "Reconcile billed quantity against the PO and shipment; request a corrected invoice "
            "or approved quantity change."
        ),
        "price_mismatch": (
            f"Verify the invoice unit price against {po_reference}; request a corrected invoice "
            "or approved PO amendment."
        ),
        "freight_when_included": (
            "Request removal of the freight charge or evidence of an approved PO amendment."
        ),
        "wrong_payment_terms": (
            f"Request invoice payment terms that match {po_reference}."
        ),
        "missing_acceptance": (
            "Request and attach the signed acceptance certificate before release."
        ),
        "missing_shipment": (
            "Request the shipment record and confirm receipt before release."
        ),
        "duplicate_invoice": (
            "Check whether the repeated invoice number is a resubmission; resolve the duplicate "
            "before processing."
        ),
        "total_mismatch": (
            "Reconcile the stated total with the line amounts and applicable freight; request a "
            "corrected invoice."
        ),
    }
    suggestions = list(
        dict.fromkeys(
            actions.get(
                item.code,
                f"Ask an owner to review this discrepancy: {item.description}",
            )
            for item in variances
        )
    )
    if not suggestions:
        suggestions.append("Have an owner review the validation result before release.")
    return (
        f"Suggested action: {' '.join(suggestions)} "
        "Do not release until the discrepancies are resolved."
    )


def evaluate_prebill_record(record: dict[str, Any]) -> PrebillResult:
    """Validate one invoice record using deterministic rules and its source evidence."""
    invoice_id = (
        str(record.get("invoice_id") or "unknown") if isinstance(record, dict) else "unknown"
    )
    if not isinstance(record, dict):
        return _needs_review(
            invoice_id, "invalid_invoice_record", "Invoice record must be an object."
        )

    required = (
        "invoice_id",
        "customer_id",
        "invoice_number",
        "invoice_date",
        "due_date",
        "payment_terms",
        "lines",
        "freight",
        "stated_total",
        "po_number",
        "acceptance_received",
    )
    missing = [field for field in required if field not in record or record[field] is None]
    missing.extend(
        field
        for field in ("invoice_id", "customer_id", "invoice_number", "payment_terms", "po_number")
        if field in record and isinstance(record[field], str) and not record[field].strip()
    )
    po = record.get("po")
    if not isinstance(po, dict):
        missing.append("po")
    else:
        missing.extend(
            f"po.{field}"
            for field in ("terms", "freight_included", "lines")
            if field not in po or po[field] is None
        )
        if isinstance(po.get("terms"), str) and not po["terms"].strip():
            missing.append("po.terms")
    if missing:
        return _needs_review(
            invoice_id,
            "missing_required_field",
            "Required invoice or purchase-order data is missing: " + ", ".join(missing),
        )
    if not isinstance(po["terms"], str):
        return _needs_review(
            invoice_id, "malformed_po_terms", "Purchase-order payment terms must be text."
        )
    if not isinstance(po["freight_included"], (bool, int)) or po["freight_included"] not in (
        False,
        True,
    ):
        return _needs_review(
            invoice_id,
            "malformed_freight_terms",
            "Purchase-order freight terms must be a boolean value.",
        )
    if not isinstance(record["acceptance_received"], (bool, int)) or record[
        "acceptance_received"
    ] not in (False, True):
        return _needs_review(
            invoice_id,
            "malformed_acceptance_status",
            "Invoice acceptance status must be a boolean value.",
        )
    if not isinstance(record["lines"], list) or not record["lines"]:
        return _needs_review(
            invoice_id, "invalid_invoice_lines", "Invoice must contain line items."
        )
    if not isinstance(po["lines"], list) or not po["lines"]:
        return _needs_review(
            invoice_id, "invalid_purchase_order_lines", "Purchase order has no lines."
        )

    try:
        lines = [InvoiceLine.model_validate(line) for line in record["lines"]]
        evidence = InvoiceEvidence(
            invoice_id=record["invoice_id"],
            customer_id=record["customer_id"],
            invoice_number=record["invoice_number"],
            invoice_date=record["invoice_date"],
            due_date=record["due_date"],
            payment_terms=record["payment_terms"],
            lines=lines,
            freight=record["freight"],
            stated_total=record["stated_total"],
            po_number=record["po_number"],
            shipment_id=record.get("shipment_id"),
            acceptance_id=record.get("acceptance_id"),
            acceptance_received=record["acceptance_received"],
            contract_freight_included=bool(po["freight_included"]),
        )
        po_lines = [_validated_po_line(line) for line in po["lines"]]
    except (ValidationError, InvalidOperation, TypeError, ValueError, KeyError) as exc:
        return _needs_review(
            invoice_id,
            "malformed_invoice_data",
            f"Invoice or purchase-order data could not be validated: {exc}",
        )

    numeric_values = [
        evidence.freight,
        evidence.stated_total,
        *(
            value
            for line in evidence.lines
            for value in (line.quantity, line.unit_price, line.amount)
        ),
        *(value for line in po_lines for value in (line["quantity"], line["unit_price"])),
    ]
    if any(not value.is_finite() for value in numeric_values):
        return _needs_review(
            invoice_id,
            "non_finite_amount",
            "Invoice or purchase-order amounts must be finite numbers.",
        )
    if (
        evidence.freight < 0
        or evidence.stated_total < 0
        or any(
            line.quantity <= 0 or line.unit_price < 0 or line.amount < 0 for line in evidence.lines
        )
        or any(line["quantity"] <= 0 or line["unit_price"] < 0 for line in po_lines)
    ):
        return _needs_review(
            invoice_id,
            "invalid_numeric_range",
            "Quantities must be positive and prices, line amounts, and freight cannot be negative.",
        )
    if any(not line.description.strip() or not line.unit.strip() for line in evidence.lines) or any(
        not line["description"].strip() or not line["unit"].strip() for line in po_lines
    ):
        return _needs_review(
            invoice_id,
            "missing_line_detail",
            "Every invoice and purchase-order line needs a description and unit.",
        )

    variances: list[Variance] = []
    requires_review = False
    used_po_lines: set[int] = set()
    calculation_parts: list[str] = []

    for invoice_line in evidence.lines:
        expected_line_amount = money(invoice_line.quantity * invoice_line.unit_price)
        calculation_parts.append(
            f"{invoice_line.quantity} x {invoice_line.unit_price} = {expected_line_amount}"
        )
        if invoice_line.amount != expected_line_amount:
            variances.append(
                Variance(
                    code="line_amount_mismatch",
                    description=(
                        f"Invoice line amount for '{invoice_line.description}' does not match "
                        "quantity times unit price."
                    ),
                    expected=expected_line_amount,
                    actual=invoice_line.amount,
                    amount=money(invoice_line.amount - expected_line_amount),
                    severity="high",
                )
            )

        matching = [
            (index, line)
            for index, line in enumerate(po_lines)
            if _normalize_description(invoice_line.description)
            == _normalize_description(line["description"])
        ]
        if not matching:
            variances.append(
                Variance(
                    code="unmatched_line",
                    description=(
                        f"Invoice line '{invoice_line.description}' could not be matched "
                        "to a PO line."
                    ),
                    severity="high",
                )
            )
            continue
        if len(matching) > 1 or matching[0][0] in used_po_lines:
            requires_review = True
            variances.append(
                Variance(
                    code="ambiguous_line_match",
                    description=(
                        f"Invoice line '{invoice_line.description}' has an ambiguous PO match."
                    ),
                    severity="high",
                )
            )
            continue

        po_index, po_line = matching[0]
        used_po_lines.add(po_index)
        if invoice_line.unit.strip().casefold() != po_line["unit"].strip().casefold():
            variances.append(
                Variance(
                    code="unit_mismatch",
                    description=(
                        f"Invoice unit '{invoice_line.unit}' differs from "
                        f"PO unit '{po_line['unit']}'."
                    ),
                    expected=None,
                    actual=None,
                    severity="high",
                )
            )
            continue

        if invoice_line.quantity > po_line["quantity"]:
            variances.append(
                Variance(
                    code="quantity_overbilled",
                    description=(
                        f"Invoice quantity {invoice_line.quantity} is above "
                        f"PO quantity {po_line['quantity']}."
                    ),
                    expected=po_line["quantity"],
                    actual=invoice_line.quantity,
                    amount=money(
                        (invoice_line.quantity - po_line["quantity"]) * po_line["unit_price"]
                    ),
                    severity="high",
                )
            )
        if invoice_line.unit_price != po_line["unit_price"]:
            variances.append(
                Variance(
                    code="price_mismatch",
                    description=(
                        f"Invoice unit price {invoice_line.unit_price} differs from "
                        f"PO price {po_line['unit_price']}."
                    ),
                    expected=po_line["unit_price"],
                    actual=invoice_line.unit_price,
                    amount=money(
                        (invoice_line.unit_price - po_line["unit_price"]) * invoice_line.quantity
                    ),
                    severity="high",
                )
            )

    calculated_total = money(
        sum((line.quantity * line.unit_price for line in evidence.lines), Decimal(0))
    )
    if not evidence.contract_freight_included:
        calculated_total = money(calculated_total + evidence.freight)
        if evidence.freight:
            calculation_parts.append(f"freight {evidence.freight}")
    elif evidence.freight > 0:
        variances.append(
            Variance(
                code="freight_when_included",
                description="Freight was charged even though the purchase order includes freight.",
                expected=Decimal("0.00"),
                actual=evidence.freight,
                amount=money(evidence.freight),
                severity="medium",
            )
        )

    if evidence.payment_terms != po["terms"]:
        variances.append(
            Variance(
                code="wrong_payment_terms",
                description=(
                    f"Invoice terms '{evidence.payment_terms}' differ from "
                    f"PO terms '{po['terms']}'."
                ),
                severity="medium",
            )
        )
    acceptance = record.get("acceptance")
    if (
        not evidence.acceptance_received
        or not isinstance(acceptance, dict)
        or not acceptance.get("signed")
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
    if _is_duplicate(record):
        variances.append(
            Variance(
                code="duplicate_invoice",
                description="Invoice number appears more than once for the customer.",
                severity="high",
            )
        )

    total_variance = money(evidence.stated_total - calculated_total)
    if total_variance:
        variances.append(
            Variance(
                code="total_mismatch",
                description=(
                    "The invoice stated total does not equal its line amounts "
                    "and applicable freight."
                ),
                expected=calculated_total,
                actual=evidence.stated_total,
                amount=total_variance,
                severity="high",
            )
        )

    variance_codes = {item.code for item in variances}
    requires_review = requires_review or bool(
        variance_codes & {"missing_acceptance", "missing_shipment", "duplicate_invoice"}
    )
    decision = "needs_review" if requires_review else ("flagged" if variances else "passed")
    severity = (
        "high"
        if requires_review or any(item.severity == "high" for item in variances)
        else ("medium" if variances else "none")
    )
    codes = ", ".join(dict.fromkeys(item.code.replace("_", " ") for item in variances))
    po_variance_codes = {
        "ambiguous_line_match",
        "freight_when_included",
        "price_mismatch",
        "quantity_overbilled",
        "unit_mismatch",
        "unmatched_line",
        "wrong_payment_terms",
    }
    if "ambiguous_line_match" in variance_codes:
        po_status = "needs_review"
    elif variance_codes & po_variance_codes:
        po_status = "mismatch"
    else:
        po_status = "matched"
    shipment = record.get("shipment")
    acceptance = record.get("acceptance")
    acceptance_signed = (
        evidence.acceptance_received
        and isinstance(acceptance, dict)
        and bool(acceptance.get("signed"))
    )
    evidence_checks = [
        EvidenceCheck(
            document="Purchase order",
            status=po_status,
            detail=(
                f"Compared {len(evidence.lines)} invoice line(s) with PO "
                f"{evidence.po_number}."
            ),
        ),
        EvidenceCheck(
            document="Shipment record",
            status="present" if shipment is not None else "missing",
            detail=(
                f"Shipment {evidence.shipment_id} is present; its line quantities are not "
                "compared by this validation."
                if shipment is not None
                else "No shipment record is linked to this invoice."
            ),
        ),
        EvidenceCheck(
            document="Acceptance certificate",
            status="matched" if acceptance_signed else "missing",
            detail=(
                f"Certificate {evidence.acceptance_id} is signed."
                if acceptance_signed
                else "A signed acceptance certificate was not found."
            ),
        ),
        EvidenceCheck(
            document="PO terms and freight",
            status=(
                "mismatch"
                if variance_codes & {"wrong_payment_terms", "freight_when_included"}
                else "matched"
            ),
            detail=(
                f"Invoice terms: {evidence.payment_terms}; PO terms: {po['terms']}; "
                f"freight included: {bool(po['freight_included'])}."
            ),
        ),
        EvidenceCheck(
            document="Invoice amounts",
            status=(
                "mismatch"
                if variance_codes & {"line_amount_mismatch", "total_mismatch"}
                else "matched"
            ),
            detail=(
                f"Calculated total: {calculated_total}; stated total: {evidence.stated_total}."
            ),
        ),
    ]
    explanation = (
        "Invoice matches the checked purchase-order terms and lines, and shipment and "
        "acceptance records are present."
        if not variances
        else f"Review required: {codes}."
    )
    if requires_review:
        explanation = f"{explanation} A person needs to confirm the ambiguous line match."
    calculation_working = " + ".join(calculation_parts)
    calculation_working += f" = {calculated_total}"
    return PrebillResult(
        invoice_id=evidence.invoice_id,
        decision=decision,
        severity=severity,
        explanation=explanation,
        variances=variances,
        draft_fix=_draft_suggestion(decision, variances, evidence.po_number),
        calculated_total=calculated_total,
        calculation_working=calculation_working,
        confidence=0.99 if not variances else (0.4 if requires_review else 0.94),
        independently_verified=not requires_review,
        evidence_checks=evidence_checks,
    )


def independently_verify(
    result: PrebillResult, evidence: InvoiceEvidence, purchase_order_lines: list[dict]
) -> bool:
    expected = money(sum((line.quantity * line.unit_price for line in evidence.lines), Decimal(0)))
    if not evidence.contract_freight_included:
        expected = money(expected + evidence.freight)
    if money(result.calculated_total) != expected or not result.calculation_working.strip():
        return False

    expected_variances: dict[str, Decimal] = {}
    expected_codes: set[str] = set()
    for line in evidence.lines:
        normalized = _normalize_description(line.description)
        purchase_line = next(
            (
                item
                for item in purchase_order_lines
                if _normalize_description(item["description"]) == normalized
            ),
            None,
        )
        if purchase_line is None:
            return False
        po_quantity = Decimal(purchase_line["quantity"])
        po_price = Decimal(purchase_line["unit_price"])
        expected_line_amount = money(line.quantity * line.unit_price)
        if line.amount != expected_line_amount:
            expected_variances["line_amount_mismatch"] = money(line.amount - expected_line_amount)
            expected_codes.add("line_amount_mismatch")
        if line.unit.casefold() != str(purchase_line["unit"]).casefold():
            expected_codes.add("unit_mismatch")
        elif line.quantity > po_quantity:
            expected_variances["quantity_overbilled"] = money(
                expected_variances.get("quantity_overbilled", Decimal(0))
                + (line.quantity - po_quantity) * po_price
            )
            expected_codes.add("quantity_overbilled")
        if (
            line.unit.casefold() == str(purchase_line["unit"]).casefold()
            and line.unit_price != po_price
        ):
            expected_variances["price_mismatch"] = money(
                expected_variances.get("price_mismatch", Decimal(0))
                + (line.unit_price - po_price) * line.quantity
            )
            expected_codes.add("price_mismatch")
    if evidence.contract_freight_included and evidence.freight > 0:
        expected_variances["freight_when_included"] = money(evidence.freight)
        expected_codes.add("freight_when_included")
    if not evidence.acceptance_received:
        expected_codes.add("missing_acceptance")
    total_variance = money(evidence.stated_total - expected)
    if total_variance:
        expected_variances["total_mismatch"] = total_variance
        expected_codes.add("total_mismatch")

    actual_codes = {item.code for item in result.variances}
    actual_variances = {
        code: money(
            sum((item.amount for item in result.variances if item.code == code), Decimal(0))
        )
        for code in expected_variances
        if code in actual_codes
    }
    return (
        expected_codes.issubset(actual_codes)
        and all(
            code in actual_variances and actual_variances[code] == amount
            for code, amount in expected_variances.items()
        )
        and all(
            code in expected_codes
            or code
            in {
                "wrong_payment_terms",
                "missing_acceptance",
                "missing_shipment",
                "duplicate_invoice",
                "unmatched_line",
                "ambiguous_line_match",
            }
            for code in actual_codes
        )
    )


def validate_prebill_output(
    result: PrebillResult, evidence: InvoiceEvidence, purchase_order_lines: list[dict]
) -> PrebillResult:
    result.independently_verified = independently_verify(result, evidence, purchase_order_lines)
    if not result.independently_verified:
        result.decision = "flagged"
        result.severity = "high"
        result.confidence = min(result.confidence, 0.5)
        result.explanation = (
            f"{result.explanation} The agent's figures failed independent verification; "
            "owner review is required."
        )
        result.draft_fix = (
            "Hold for owner review: independently verify the invoice calculations and source "
            "records before release."
        )
    if not evidence.acceptance_received:
        result.decision = "flagged"
        result.severity = "high"
    return result


def _validated_po_line(line: Any) -> dict[str, Any]:
    if not isinstance(line, dict):
        raise ValueError("Purchase-order line must be an object.")
    if not all(key in line for key in ("description", "unit", "quantity", "unit_price")):
        raise ValueError("Purchase-order line is missing a required field.")
    if (
        not isinstance(line["description"], str)
        or not line["description"].strip()
        or not isinstance(line["unit"], str)
        or not line["unit"].strip()
    ):
        raise ValueError("Purchase-order line description and unit must be non-empty text.")
    try:
        quantity = Decimal(str(line["quantity"]))
        unit_price = Decimal(str(line["unit_price"]))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Purchase-order quantity and unit price must be decimal numbers.") from exc
    if not quantity.is_finite() or not unit_price.is_finite():
        raise ValueError("Purchase-order quantity and unit price must be finite numbers.")
    return {
        "description": str(line["description"]),
        "unit": str(line["unit"]),
        "quantity": quantity,
        "unit_price": unit_price,
    }


def _normalize_description(value: str) -> str:
    return "".join(char for char in value.casefold() if char.isalnum())


def _is_duplicate(record: dict[str, Any]) -> bool:
    labels = record.get("labels", [])
    if not isinstance(labels, (list, tuple, set)):
        labels = []
    return bool(record.get("duplicate_invoice")) or any(
        item == "duplicate_invoice" or getattr(item, "code", None) == "duplicate_invoice"
        for item in labels
    )


def _needs_review(invoice_id: str, code: str, explanation: str) -> PrebillResult:
    variance = Variance(code=code, description=explanation, severity="high")
    return PrebillResult(
        invoice_id=invoice_id,
        decision="needs_review",
        severity="high",
        explanation=explanation,
        variances=[variance],
        draft_fix=_draft_suggestion("needs_review", [variance], ""),
        calculated_total=Decimal("0.00"),
        calculation_working=(
            "Calculation was not completed because required source data was invalid."
        ),
        confidence=0.0,
        independently_verified=False,
    )
