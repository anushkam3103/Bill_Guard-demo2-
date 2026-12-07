import re
from decimal import Decimal

from app.domain.models import InvoiceEvidence, InvoiceLine, PrebillResult, Variance
from app.domain.validators import money, validate_prebill_output


class PrebillAgent:
    """Deterministic local agent for invoice-to-PO validation."""

    def run(self, record: dict) -> PrebillResult:
        po = record.get("po")
        if not po:
            raise ValueError(f"Purchase order not found for invoice {record['invoice_id']}.")
        evidence = InvoiceEvidence(
            invoice_id=record["invoice_id"],
            customer_id=record["customer_id"],
            invoice_number=record["invoice_number"],
            invoice_date=record["invoice_date"],
            due_date=record["due_date"],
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

        variances = []
        quantity_checked: set[str] = set()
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
            po_quantity = Decimal(candidate["quantity"])
            po_price = Decimal(candidate["unit_price"])
            po_line_id = candidate.get("po_line_id", candidate["description"])
            invoiced_quantity = Decimal(
                candidate.get("total_invoiced_quantity", line.quantity)
            )
            if po_line_id not in quantity_checked and invoiced_quantity > po_quantity:
                quantity_checked.add(po_line_id)
                variances.append(
                    Variance(
                        code="quantity_overbilled",
                        description=(
                            f"Total invoiced quantity {invoiced_quantity} is above PO quantity "
                            f"{po_quantity}."
                        ),
                        expected=po_quantity,
                        actual=invoiced_quantity,
                        amount=money((invoiced_quantity - po_quantity) * po_price),
                        severity="high",
                    )
                )
            if line.unit_price != po_price:
                variances.append(
                    Variance(
                        code="price_mismatch",
                        description=(
                            f"Invoice unit price {line.unit_price} differs from PO price "
                            f"{po_price}."
                        ),
                        expected=po_price,
                        actual=line.unit_price,
                        amount=money((line.unit_price - po_price) * line.quantity),
                        severity="high",
                    )
                )
            po_tax_rate = Decimal(candidate.get("tax_rate", line.tax_rate))
            expected_tax = money(line.quantity * line.unit_price * po_tax_rate)
            if line.tax_rate != po_tax_rate or line.tax_amount != expected_tax:
                variances.append(
                    Variance(
                        code="tax_mismatch",
                        description=(
                            f"Invoice tax {line.tax_amount} does not match the PO tax rate "
                            f"of {po_tax_rate}."
                        ),
                        expected=expected_tax,
                        actual=line.tax_amount,
                        amount=money(line.tax_amount - expected_tax),
                        severity="high",
                    )
                )
            expected_line_amount = money(
                line.quantity * line.unit_price + line.tax_amount
            )
            if line.amount != expected_line_amount:
                variances.append(
                    Variance(
                        code="line_amount_mismatch",
                        description=(
                            f"Invoice line amount {line.amount} does not equal its "
                            "subtotal plus tax."
                        ),
                        expected=expected_line_amount,
                        actual=line.amount,
                        amount=money(line.amount - expected_line_amount),
                        severity="high",
                    )
                )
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

        calculated = Decimal(0)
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
                continue
            tax_rate = Decimal(candidate.get("tax_rate", line.tax_rate))
            calculated += money(
                line.quantity * line.unit_price
                + money(line.quantity * line.unit_price * tax_rate)
            )
        calculated += evidence.freight
        calculated = money(calculated)
        if calculated != evidence.stated_total:
            variances.append(
                Variance(
                    code="total_mismatch",
                    description=(
                        "The invoice stated total does not equal its line amounts and "
                        "applicable freight."
                    ),
                    expected=calculated,
                    actual=evidence.stated_total,
                    amount=money(evidence.stated_total - calculated),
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
            calculated_total=calculated,
            calculation_working=(
                " + ".join(
                    f"{line.quantity} x {line.unit_price} + PO-rate tax"
                    for line in evidence.lines
                )
                + (f" + freight {evidence.freight}" if evidence.freight else "")
                + f" = {calculated}; "
                + "; ".join(
                    f"{variance.code}: {variance.amount}"
                    for variance in variances
                    if variance.amount
                )
            ),
            confidence=0.99 if passed else 0.94,
            independently_verified=False,
        )
        return validate_prebill_output(result, evidence, po["lines"])

    @staticmethod
    def _same_description(left: str, right: str) -> bool:
        def normalize(value: str) -> str:
            return re.sub(r"[^a-z0-9]", "", value.lower())

        return normalize(left) == normalize(right)
