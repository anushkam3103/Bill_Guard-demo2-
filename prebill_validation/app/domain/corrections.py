from copy import deepcopy
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.domain.models import PrebillResult

CENT = Decimal("0.01")
CORRECTABLE_CODES = {
    "line_amount_mismatch",
    "price_mismatch",
    "quantity_overbilled",
    "freight_when_included",
    "wrong_payment_terms",
    "total_mismatch",
}


def build_correction_proposal(
    record: dict[str, Any], result: PrebillResult
) -> dict[str, Any] | None:
    codes = {variance.code for variance in result.variances}
    if result.decision != "flagged" or not codes or not codes.issubset(CORRECTABLE_CODES):
        return None

    purchase_order = record.get("po")
    if not isinstance(purchase_order, dict):
        return None
    po_lines = purchase_order.get("lines")
    if not isinstance(po_lines, list):
        return None

    proposed_lines = deepcopy(record["lines"])
    normalized_po_lines: dict[str, list[dict[str, Any]]] = {}
    for line in po_lines:
        normalized_po_lines.setdefault(_normalize(line["description"]), []).append(line)

    shipment_lines = (record.get("shipment") or {}).get("lines", [])
    for line in proposed_lines:
        matches = normalized_po_lines.get(_normalize(line["description"]), [])
        if len(matches) != 1:
            return None
        po_line = matches[0]

        if "price_mismatch" in codes:
            line["unit_price"] = str(po_line["unit_price"])
        if "quantity_overbilled" in codes and Decimal(str(line["quantity"])) > Decimal(
            str(po_line["quantity"])
        ):
            shipped = [
                shipped_line
                for shipped_line in shipment_lines
                if _normalize(shipped_line["description"]) == _normalize(line["description"])
            ]
            if len(shipped) != 1:
                return None
            shipped_quantity = Decimal(str(shipped[0]["quantity"]))
            if shipped_quantity <= 0 or shipped_quantity > Decimal(str(po_line["quantity"])):
                return None
            line["quantity"] = str(shipped_quantity)

        quantity = Decimal(str(line["quantity"]))
        unit_price = Decimal(str(line["unit_price"]))
        line["amount"] = str((quantity * unit_price).quantize(CENT, rounding=ROUND_HALF_UP))

    payment_terms = (
        purchase_order["terms"] if "wrong_payment_terms" in codes else record["payment_terms"]
    )
    freight = Decimal(str(record["freight"]))
    if "freight_when_included" in codes:
        freight = Decimal("0.00")
    elif purchase_order["freight_included"]:
        freight = Decimal(str(record["freight"]))

    line_total = sum(
        (Decimal(str(line["amount"])) for line in proposed_lines),
        Decimal("0.00"),
    )
    if purchase_order["freight_included"]:
        stated_total = line_total
    else:
        stated_total = line_total + freight

    return {
        "payment_terms": payment_terms,
        "freight": str(freight.quantize(CENT, rounding=ROUND_HALF_UP)),
        "stated_total": str(stated_total.quantize(CENT, rounding=ROUND_HALF_UP)),
        "lines": proposed_lines,
    }


def invoice_correction_values(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "payment_terms": record["payment_terms"],
        "freight": str(record["freight"]),
        "stated_total": str(record["stated_total"]),
        "lines": deepcopy(record["lines"]),
    }


def apply_correction_proposal(
    record: dict[str, Any], proposal: dict[str, Any]
) -> dict[str, Any]:
    return {
        **record,
        "payment_terms": proposal["payment_terms"],
        "freight": proposal["freight"],
        "stated_total": proposal["stated_total"],
        "lines": deepcopy(proposal["lines"]),
    }


def _normalize(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())
