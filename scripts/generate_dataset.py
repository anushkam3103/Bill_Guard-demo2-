"""Generate reproducible synthetic Order-to-Cash pre-bill datasets."""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, cast

import pandas as pd
from faker import Faker
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SEED = 20261125
SLOW_REGION = "North"
REGIONS = {
    "North": ("Delhi", "Jaipur", "Lucknow", "Chandigarh", "Dehradun"),
    "South": ("Chennai", "Bengaluru", "Hyderabad", "Kochi", "Coimbatore"),
    "West": ("Mumbai", "Pune", "Ahmedabad", "Surat", "Nagpur"),
}
BRAND_STEMS = (
    "Asterion",
    "Nuvanta",
    "Veltrix",
    "Orbinex",
    "Kaventra",
    "Zorvix",
    "Elvaron",
    "Trevanta",
    "Mirexon",
    "Avyrona",
    "Corvanta",
    "Nexviro",
    "Talmora",
    "Virelia",
    "Orynex",
)
PRODUCTS: tuple[tuple[str, str, int, Decimal], ...] = (
    ("PRD-001", "Centrifugal water pump", 18500, Decimal("0.18")),
    ("PRD-002", "Industrial valve assembly", 7400, Decimal("0.18")),
    ("PRD-003", "Stainless steel fastener kit", 1250, Decimal("0.18")),
    ("PRD-004", "Precision gear set", 9600, Decimal("0.18")),
    ("PRD-005", "Hydraulic cylinder", 22800, Decimal("0.18")),
    ("PRD-006", "Electrical control panel", 31500, Decimal("0.18")),
    ("PRD-007", "Conveyor roller assembly", 6800, Decimal("0.18")),
    ("PRD-008", "Food-grade mixing tank", 46500, Decimal("0.18")),
    ("PRD-009", "Forged steel coupling", 3850, Decimal("0.18")),
    ("PRD-010", "Industrial gasket pack", 920, Decimal("0.18")),
    ("PRD-011", "Protective work gloves", 340, Decimal("0.12")),
    ("PRD-012", "Packaging machine sensor", 5200, Decimal("0.18")),
)
DEFECT_LABELS = (
    "Price mismatch",
    "Quantity over-billed",
    "Freight charged when contract includes freight",
    "Missing acceptance certificate",
    "Wrong payment terms",
    "Duplicate invoice",
)
DEFAULT_DEFECT_DISTRIBUTION = {label: 10 for label in DEFECT_LABELS}
MONEY = Decimal("0.01")


def rounded_money(value: Decimal | int | float) -> float:
    return float(Decimal(str(value)).quantize(MONEY, rounding=ROUND_HALF_UP))


def tax_for(quantity: int, unit_price: int, tax_rate: Decimal) -> float:
    return rounded_money(
        Decimal(quantity) * Decimal(str(unit_price)) * Decimal(str(tax_rate))
    )


def money_text(value: Any) -> str:
    return f"{Decimal(str(value)).quantize(MONEY, rounding=ROUND_HALF_UP):.2f}"


def parse_defect_distribution(value: str | None) -> dict[str, int]:
    if value is None:
        return DEFAULT_DEFECT_DISTRIBUTION.copy()
    if value.lstrip().startswith("{"):
        raw: Any = json.loads(value)
    else:
        candidate = Path(value)
        if not candidate.is_file():
            raise ValueError(
                "Defect distribution must be a JSON object or a path to a JSON file."
            )
        raw = json.loads(candidate.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Defect distribution must be a JSON object.")
    raw_mapping: dict[str, object] = {}
    for label, count in cast(dict[object, object], raw).items():
        if not isinstance(label, str):
            raise ValueError("Defect category names must be strings.")
        raw_mapping[label] = count
    unknown = set(raw_mapping) - set(DEFECT_LABELS)
    if unknown:
        raise ValueError(f"Unknown defect categories: {', '.join(sorted(unknown))}")
    distribution = {label: 0 for label in DEFECT_LABELS}
    for label, count in raw_mapping.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"Defect count for {label!r} must be a non-negative integer.")
        distribution[label] = count
    return distribution


def make_invoice_line(
    invoice_id: str, po_line: dict[str, Any], quantity: int, unit_price: int | None = None
) -> dict[str, Any]:
    price = int(unit_price if unit_price is not None else po_line["unit_price"])
    subtotal = quantity * price
    tax = tax_for(quantity, price, po_line["tax_rate"])
    return {
        "invoice_line_id": "",
        "invoice_id": invoice_id,
        "po_line_id": po_line["po_line_id"],
        "product_id": po_line["product_id"],
        "product_name": po_line["product_name"],
        "quantity": quantity,
        "uom": po_line["uom"],
        "unit_price": price,
        "tax_rate": float(po_line["tax_rate"]),
        "line_subtotal": rounded_money(subtotal),
        "tax_amount": tax,
        "line_total": rounded_money(Decimal(str(subtotal)) + Decimal(str(tax))),
    }


def recalculate_invoice(invoice: dict[str, Any], lines: list[dict[str, Any]]) -> None:
    subtotal = sum(Decimal(str(line["line_subtotal"])) for line in lines)
    tax = sum(Decimal(str(line["tax_amount"])) for line in lines)
    freight = Decimal(str(invoice["freight_amount"]))
    invoice["subtotal"] = rounded_money(subtotal)
    invoice["tax_amount"] = rounded_money(tax)
    invoice["total_amount"] = rounded_money(subtotal + tax + freight)


def generate_customers(rng: random.Random, fake: Faker) -> list[dict[str, Any]]:
    stems = list(BRAND_STEMS)
    rng.shuffle(stems)
    customers: list[dict[str, Any]] = []
    for index, (region, cities) in enumerate(
        ((region, cities) for region, cities in REGIONS.items() for _ in range(5)),
        start=1,
    ):
        delay = rng.randint(28, 46) if region == SLOW_REGION else rng.randint(4, 13)
        customers.append(
            {
                "customer_id": f"CUST-{index:04d}",
                "customer_name": (
                    f"{fake.first_name()} {fake.last_name()} {stems[index - 1]} "
                    "Manufacturing Pvt Ltd"
                ),
                "region": region,
                "city": rng.choice(cities),
                "country": "India",
                "currency": "INR",
                "historical_avg_days_to_pay": delay,
            }
        )
    return customers


def generate_contracts(
    customers: list[dict[str, Any]], rng: random.Random
) -> list[dict[str, Any]]:
    contracts: list[dict[str, Any]] = []
    for index, customer in enumerate(customers, start=1):
        included = index <= 6 or rng.random() < 0.25
        terms = rng.choice((30, 45, 60))
        contracts.append(
            {
                "contract_id": f"CTR-{index:04d}",
                "customer_id": customer["customer_id"],
                "effective_date": "2025-01-01",
                "payment_terms_days": terms,
                "freight_included_in_price": included,
                "freight_rule": (
                    "Freight included in unit price"
                    if included
                    else "Freight charged at actuals"
                ),
                "pricing_clause": (
                    "Fixed INR unit price per PO line; changes require an "
                    "approved contract amendment."
                ),
                "currency": "INR",
            }
        )
    return contracts


def generate_purchase_orders(
    customers: list[dict[str, Any]],
    contracts: list[dict[str, Any]],
    rng: random.Random,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, list[dict[str, Any]]],
]:
    contracts_by_customer = {row["customer_id"]: row for row in contracts}
    ordered_customers = [customer for customer in customers for _ in range(20)]
    rng.shuffle(ordered_customers)
    purchase_orders: list[dict[str, Any]] = []
    po_lines: list[dict[str, Any]] = []
    lines_by_po: dict[str, list[dict[str, Any]]] = {}
    base_date = date(2025, 1, 1)

    for po_index, customer in enumerate(ordered_customers, start=1):
        po_id = f"PO-{po_index:04d}"
        contract = contracts_by_customer[customer["customer_id"]]
        po_date = base_date + timedelta(days=rng.randint(0, 420))
        selected_products: list[tuple[str, str, int, Decimal]] = rng.sample(
            PRODUCTS, rng.randint(1, 3)
        )
        lines: list[dict[str, Any]] = []
        for line_index, product in enumerate(selected_products, start=1):
            product_id, product_name, unit_price, tax_rate = product
            quantity = rng.randint(12, 180)
            line: dict[str, Any] = {
                "po_line_id": f"{po_id}-L{line_index:02d}",
                "po_id": po_id,
                "product_id": product_id,
                "product_name": product_name,
                "quantity": quantity,
                "uom": "units",
                "unit_price": unit_price,
                "tax_rate": float(tax_rate),
                "line_subtotal": rounded_money(quantity * unit_price),
                "tax_amount": tax_for(quantity, unit_price, tax_rate),
            }
            lines.append(line)
            po_lines.append(line)
        lines_by_po[po_id] = lines
        subtotal = sum(Decimal(str(line["line_subtotal"])) for line in lines)
        tax = sum(Decimal(str(line["tax_amount"])) for line in lines)
        certificate_id = f"AC-{po_id}"
        purchase_orders.append(
            {
                "po_id": po_id,
                "customer_id": customer["customer_id"],
                "contract_id": contract["contract_id"],
                "po_date": po_date.isoformat(),
                "requested_delivery_date": (po_date + timedelta(days=rng.randint(20, 75))).isoformat(),
                "currency": "INR",
                "acceptance_certificate_id": certificate_id,
                "acceptance_certificate_path": (
                    f"acceptance_certificates/{certificate_id}.pdf"
                    if certificate_id
                    else ""
                ),
                "subtotal": rounded_money(subtotal),
                "tax_amount": rounded_money(tax),
                "total_amount": rounded_money(subtotal + tax),
            }
        )
    return purchase_orders, po_lines, lines_by_po


def generate_shipments(
    purchase_orders: list[dict[str, Any]],
    lines_by_po: dict[str, list[dict[str, Any]]],
    rng: random.Random,
) -> list[dict[str, Any]]:
    shipments: list[dict[str, Any]] = []
    for po in purchase_orders:
        po_date = date.fromisoformat(po["po_date"])
        for line in lines_by_po[po["po_id"]]:
            split = rng.random() < 0.3
            if split:
                first_quantity = rng.randint(1, line["quantity"] - 1)
                quantities = (first_quantity, line["quantity"] - first_quantity)
            else:
                quantities = (line["quantity"],)
            for part, quantity in enumerate(quantities, start=1):
                shipments.append(
                    {
                        "shipment_id": f"SHP-{len(shipments) + 1:05d}",
                        "po_id": po["po_id"],
                        "po_line_id": line["po_line_id"],
                        "customer_id": po["customer_id"],
                        "shipment_date": (
                            po_date + timedelta(days=10 + part * 3)
                        ).isoformat(),
                        "shipped_quantity": quantity,
                        "uom": line["uom"],
                        "shipment_status": "Partial" if part == 1 and len(quantities) > 1 else "Complete",
                    }
                )
    return shipments


def create_certificate(
    destination: Path,
    certificate_id: str,
    po: dict[str, Any],
    customer: dict[str, Any],
    lines: list[dict[str, Any]],
    fake: Faker,
) -> None:
    page = canvas.Canvas(str(destination), pagesize=A4, invariant=1)
    page.setTitle("Synthetic Acceptance Certificate")
    page.setFont("Helvetica-Bold", 16)
    page.drawString(55, 790, "SYNTHETIC ACCEPTANCE CERTIFICATE")
    page.setFont("Helvetica", 10)
    page.drawString(55, 760, f"Certificate ID: {certificate_id}")
    page.drawString(55, 742, f"Purchase order: {po['po_id']}")
    page.drawString(55, 724, f"Customer: {customer['customer_name']}")
    page.drawString(55, 706, f"Location: {customer['city']}, India")
    page.drawString(55, 688, f"Acceptance date: {po['requested_delivery_date']}")
    page.drawString(55, 654, "Accepted items:")
    y = 634
    for line in lines:
        page.drawString(
            70,
            y,
            f"{line['product_name']} - {line['quantity']} {line['uom']}",
        )
        y -= 18
        if y < 150:
            page.showPage()
            page.setFont("Helvetica", 10)
            y = 790
    page.drawString(55, max(y - 30, 100), "Synthetic sign-off:")
    page.setFont("Helvetica-Oblique", 11)
    page.drawString(55, max(y - 48, 82), f"{fake.name()} - Authorized Signatory")
    page.setFont("Helvetica", 8)
    page.drawString(55, 45, "Fictional document generated for testing; not a legal record.")
    page.save()


def generate_invoices(
    purchase_orders: list[dict[str, Any]],
    contracts: list[dict[str, Any]],
    lines_by_po: dict[str, list[dict[str, Any]]],
    rng: random.Random,
    defect_distribution: dict[str, int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    contracts_by_id = {contract["contract_id"]: contract for contract in contracts}
    split_po_ids = {po["po_id"] for po in purchase_orders[:100]}
    invoices: list[dict[str, Any]] = []
    invoice_lines: list[dict[str, Any]] = []
    invoice_lines_by_id: dict[str, list[dict[str, Any]]] = {}
    invoices_by_po: dict[str, list[dict[str, Any]]] = {}
    for po in purchase_orders:
        contract = contracts_by_id[po["contract_id"]]
        invoice_date = date.fromisoformat(po["po_date"]) + timedelta(days=rng.randint(10, 35))
        split = po["po_id"] in split_po_ids
        for part in range(2 if split else 1):
            invoice_id = f"INV-{len(invoices) + 1:04d}"
            terms = contract["payment_terms_days"]
            freight = (
                0
                if contract["freight_included_in_price"] or part > 0
                else rng.randint(800, 6500)
            )
            invoice: dict[str, Any] = {
                "invoice_id": invoice_id,
                "invoice_number": f"IN-{invoice_date.year}-{len(invoices) + 1:05d}",
                "customer_id": po["customer_id"],
                "po_id": po["po_id"],
                "contract_id": po["contract_id"],
                "invoice_date": invoice_date.isoformat(),
                "payment_terms_days": terms,
                "due_date": (invoice_date + timedelta(days=terms)).isoformat(),
                "currency": "INR",
                "freight_amount": freight,
                "subtotal": 0.0,
                "tax_amount": 0.0,
                "total_amount": 0.0,
                "acceptance_certificate_id": po["acceptance_certificate_id"],
            }
            rows: list[dict[str, Any]] = []
            for po_line in lines_by_po[po["po_id"]]:
                quantity = po_line["quantity"]
                if split:
                    quantity = (
                        quantity // 2 if part == 0 else quantity - quantity // 2
                    )
                rows.append(make_invoice_line(invoice_id, po_line, quantity))
            for line_index, row in enumerate(rows, start=1):
                row["invoice_line_id"] = f"{invoice_id}-L{line_index:02d}"
            recalculate_invoice(invoice, rows)
            invoices.append(invoice)
            invoice_lines.extend(rows)
            invoice_lines_by_id[invoice_id] = rows
            invoices_by_po.setdefault(po["po_id"], []).append(invoice)
    if len(invoices) != 400:
        raise ValueError(f"Expected 400 original invoices, got {len(invoices)}")

    labels: list[dict[str, Any]] = []
    all_invoice_ids = [invoice["invoice_id"] for invoice in invoices]
    invoice_by_id = {invoice["invoice_id"]: invoice for invoice in invoices}

    def sample_targets(
        defect_label: str, candidates: list[str], count: int
    ) -> list[str]:
        if count > len(candidates):
            raise ValueError(
                f"Requested {count} {defect_label} defects, but only "
                f"{len(candidates)} eligible invoices are available."
            )
        return rng.sample(candidates, count)

    price_count = defect_distribution["Price mismatch"]
    quantity_count = defect_distribution["Quantity over-billed"]
    shared_invoice_id = (
        rng.choice(all_invoice_ids) if price_count > 0 and quantity_count > 0 else None
    )
    price_targets = (
        [shared_invoice_id]
        + sample_targets(
            "Price mismatch",
            [invoice_id for invoice_id in all_invoice_ids if invoice_id != shared_invoice_id],
            price_count - 1,
        )
        if shared_invoice_id
        else sample_targets("Price mismatch", all_invoice_ids, price_count)
    )
    quantity_targets = (
        [shared_invoice_id]
        + sample_targets(
            "Quantity over-billed",
            [invoice_id for invoice_id in all_invoice_ids if invoice_id != shared_invoice_id],
            quantity_count - 1,
        )
        if shared_invoice_id
        else sample_targets("Quantity over-billed", all_invoice_ids, quantity_count)
    )

    freight_candidates = [
        invoice["invoice_id"]
        for invoice in invoices
        if contracts_by_id[invoice["contract_id"]]["freight_included_in_price"]
    ]
    freight_targets = sample_targets(
        "Freight charged when contract includes freight",
        freight_candidates,
        defect_distribution["Freight charged when contract includes freight"],
    )

    missing_count = defect_distribution["Missing acceptance certificate"]
    single_invoice_pos = [
        po_id for po_id, rows in invoices_by_po.items() if len(rows) == 1
    ]
    split_invoice_pos = [
        po_id for po_id, rows in invoices_by_po.items() if len(rows) == 2
    ]
    split_po_count = max(
        0, (missing_count - len(single_invoice_pos) + 1) // 2
    )
    single_po_count = missing_count - 2 * split_po_count
    if (
        split_po_count > len(split_invoice_pos)
        or single_po_count > len(single_invoice_pos)
        or single_po_count < 0
    ):
        raise ValueError(
            f"Requested {missing_count} missing-certificate defects, but at most "
            f"{len(single_invoice_pos) + 2 * len(split_invoice_pos)} invoices are eligible."
        )
    selected_missing_pos: list[str] = rng.sample(single_invoice_pos, single_po_count)
    selected_missing_pos.extend(rng.sample(split_invoice_pos, split_po_count))
    missing_certificate_targets = [
        invoice["invoice_id"]
        for po_id in selected_missing_pos
        for invoice in invoices_by_po[po_id]
    ]

    terms_targets = sample_targets(
        "Wrong payment terms",
        all_invoice_ids,
        defect_distribution["Wrong payment terms"],
    )
    non_duplicate_targets = set(
        price_targets
        + quantity_targets
        + freight_targets
        + missing_certificate_targets
        + terms_targets
    )
    duplicate_sources = [
        invoice_id
        for invoice_id in all_invoice_ids
        if invoice_id not in non_duplicate_targets
    ]
    duplicate_count = defect_distribution["Duplicate invoice"]
    if duplicate_count > len(duplicate_sources):
        raise ValueError(
            f"Requested {duplicate_count} duplicate invoices, but only "
            f"{len(duplicate_sources)} defect-free source invoices are available."
        )
    duplicate_sources = rng.sample(duplicate_sources, duplicate_count)

    def add_label(
        invoice_id: str,
        defect_label: str,
        field_name: str,
        expected_value: str,
        actual_value: str,
        details: str,
        invoice_line: dict[str, Any] | None = None,
        reference_invoice_id: str = "",
    ) -> None:
        labels.append(
            {
                "invoice_id": invoice_id,
                "defect_label": defect_label,
                "reference_invoice_id": reference_invoice_id,
                "invoice_line_id": invoice_line["invoice_line_id"] if invoice_line else "",
                "po_line_id": invoice_line["po_line_id"] if invoice_line else "",
                "field_name": field_name,
                "expected_correct_value": expected_value,
                "actual_incorrect_value": actual_value,
                "defect_details": details,
            }
        )

    po_lines_by_id = {
        line["po_line_id"]: line
        for po_lines in lines_by_po.values()
        for line in po_lines
    }

    for invoice_id in price_targets:
        invoice = invoice_by_id[invoice_id]
        line = invoice_lines_by_id[invoice_id][0]
        expected_price = int(po_lines_by_id[line["po_line_id"]]["unit_price"])
        changed_price = max(expected_price + 1, round(expected_price * 1.1))
        source_po_line = po_lines_by_id[line["po_line_id"]]
        updated = make_invoice_line(
            invoice_id, source_po_line, int(line["quantity"]), changed_price
        )
        updated["invoice_line_id"] = line["invoice_line_id"]
        line.update(updated)
        recalculate_invoice(invoice, invoice_lines_by_id[invoice_id])
        add_label(
            invoice_id,
            "Price mismatch",
            "unit_price",
            money_text(expected_price),
            money_text(changed_price),
            "The invoice unit price differs from the agreed PO line price.",
            line,
        )

    for invoice_id in quantity_targets:
        invoice = invoice_by_id[invoice_id]
        line = invoice_lines_by_id[invoice_id][0]
        expected_quantity = int(line["quantity"])
        actual_quantity = expected_quantity + rng.randint(1, 5)
        source_po_line = po_lines_by_id[line["po_line_id"]]
        updated = make_invoice_line(
            invoice_id, source_po_line, actual_quantity, int(line["unit_price"])
        )
        updated["invoice_line_id"] = line["invoice_line_id"]
        line.update(updated)
        recalculate_invoice(invoice, invoice_lines_by_id[invoice_id])
        add_label(
            invoice_id,
            "Quantity over-billed",
            "quantity",
            str(expected_quantity),
            str(actual_quantity),
            "The billed quantity exceeds the intended invoice quantity.",
            line,
        )

    for invoice_id in freight_targets:
        invoice = invoice_by_id[invoice_id]
        expected_freight = Decimal("0.00")
        actual_freight = Decimal(rng.randint(800, 6500)).quantize(MONEY)
        invoice["freight_amount"] = float(actual_freight)
        recalculate_invoice(invoice, invoice_lines_by_id[invoice_id])
        add_label(
            invoice_id,
            "Freight charged when contract includes freight",
            "freight_amount",
            money_text(expected_freight),
            money_text(actual_freight),
            "Positive freight is charged despite the contract including freight.",
        )

    purchase_orders_by_id = {po["po_id"]: po for po in purchase_orders}
    for invoice_id in missing_certificate_targets:
        invoice = invoice_by_id[invoice_id]
        po = purchase_orders_by_id[invoice["po_id"]]
        po["acceptance_certificate_id"] = ""
        po["acceptance_certificate_path"] = ""
        for invoice_for_po in invoices_by_po[po["po_id"]]:
            invoice_for_po["acceptance_certificate_id"] = ""
        add_label(
            invoice_id,
            "Missing acceptance certificate",
            "acceptance_certificate_id",
            f"AC-{po['po_id']}",
            "<missing>",
            "The linked PO has no acceptance certificate.",
        )

    for invoice_id in terms_targets:
        invoice = invoice_by_id[invoice_id]
        contract_terms = contracts_by_id[invoice["contract_id"]]["payment_terms_days"]
        incorrect_terms = next(
            option for option in (30, 45, 60) if option != contract_terms
        )
        invoice["payment_terms_days"] = incorrect_terms
        invoice["due_date"] = (
            date.fromisoformat(invoice["invoice_date"])
            + timedelta(days=incorrect_terms)
        ).isoformat()
        add_label(
            invoice_id,
            "Wrong payment terms",
            "payment_terms_days",
            f"{contract_terms} days",
            f"{incorrect_terms} days",
            "Invoice payment terms differ from the linked contract.",
        )

    for source_id in duplicate_sources:
        duplicate_source = invoice_by_id[source_id]
        duplicate_id = f"INV-{len(invoices) + 1:04d}"
        duplicate = duplicate_source.copy()
        expected_invoice_number = (
            f"IN-{date.fromisoformat(duplicate['invoice_date']).year}-{len(invoices) + 1:05d}"
        )
        duplicate["invoice_id"] = duplicate_id
        duplicate["invoice_number"] = duplicate_source["invoice_number"]
        duplicate_lines: list[dict[str, Any]] = []
        for index, source_line in enumerate(
            invoice_lines_by_id[source_id], start=1
        ):
            duplicated_line = source_line.copy()
            duplicated_line["invoice_id"] = duplicate_id
            duplicated_line["invoice_line_id"] = f"{duplicate_id}-L{index:02d}"
            duplicate_lines.append(duplicated_line)
        invoices.append(duplicate)
        invoice_lines.extend(duplicate_lines)
        invoice_lines_by_id[duplicate_id] = duplicate_lines
        invoice_by_id[duplicate_id] = duplicate
        add_label(
            duplicate_id,
            "Duplicate invoice",
            "invoice_number",
            expected_invoice_number,
            duplicate_source["invoice_number"],
            "The invoice number repeats an existing invoice.",
            reference_invoice_id=source_id,
        )

    for defect_label, expected_count in defect_distribution.items():
        actual_count = sum(label["defect_label"] == defect_label for label in labels)
        if actual_count != expected_count:
            raise ValueError(
                f"Generated {actual_count} {defect_label} defects; "
                f"expected {expected_count}."
            )
    return invoices, invoice_lines, labels


def validate_dataset(
    customers: pd.DataFrame,
    contracts: pd.DataFrame,
    purchase_orders: pd.DataFrame,
    po_lines: pd.DataFrame,
    shipments: pd.DataFrame,
    invoices: pd.DataFrame,
    invoice_lines: pd.DataFrame,
    labels: pd.DataFrame,
    output_dir: Path,
    defect_distribution: dict[str, int],
) -> list[str]:
    errors: list[str] = []

    def optional_text(value: Any) -> str:
        return "" if pd.isna(value) else str(value)

    def is_cent_amount(value: Any) -> bool:
        amount = Decimal(str(value))
        return amount == amount.quantize(MONEY, rounding=ROUND_HALF_UP)

    def check_unique(frame: pd.DataFrame, column: str, table: str) -> None:
        if frame[column].isna().any() or frame[column].astype(str).str.strip().eq("").any():
            errors.append(f"{table}.{column} contains missing IDs.")
        if frame[column].duplicated().any():
            errors.append(f"{table}.{column} contains duplicate IDs.")

    def check_fk(
        frame: pd.DataFrame, column: str, target: pd.DataFrame, target_column: str, name: str
    ) -> None:
        if frame[column].isna().any() or not frame[column].isin(target[target_column]).all():
            errors.append(f"{name} contains a missing or broken relationship.")

    def records(frame: pd.DataFrame) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], frame.to_dict("records"))

    required_columns = {
        "labels": {
            "invoice_id",
            "defect_label",
            "reference_invoice_id",
            "invoice_line_id",
            "po_line_id",
            "field_name",
            "expected_correct_value",
            "actual_incorrect_value",
            "defect_details",
        }
    }
    if not required_columns["labels"].issubset(labels.columns):
        return ["Evaluation labels are missing required expected/actual value columns."]

    po_rows = records(purchase_orders)
    po_line_rows = records(po_lines)
    invoice_rows = records(invoices)
    invoice_line_rows = records(invoice_lines)
    label_rows = records(labels)
    po_lines_by_po: dict[str, list[dict[str, Any]]] = {}
    for line in po_line_rows:
        po_lines_by_po.setdefault(line["po_id"], []).append(line)
    invoice_lines_by_invoice: dict[str, list[dict[str, Any]]] = {}
    for line in invoice_line_rows:
        invoice_lines_by_invoice.setdefault(line["invoice_id"], []).append(line)

    for frame, key, table in (
        (customers, "customer_id", "customers"),
        (contracts, "contract_id", "contracts"),
        (purchase_orders, "po_id", "purchase_orders"),
        (po_lines, "po_line_id", "purchase_order_lines"),
        (shipments, "shipment_id", "shipment_records"),
        (invoices, "invoice_id", "invoices"),
        (invoice_lines, "invoice_line_id", "invoice_line_items"),
    ):
        check_unique(frame, key, table)

    if len(customers) != 15 or customers["region"].nunique() != 3:
        errors.append("Expected 15 customers across exactly three regions.")
    if len(contracts) != 15 or contracts["customer_id"].nunique() != 15:
        errors.append("Expected one contract for each of the 15 customers.")
    if len(purchase_orders) != 300:
        errors.append(f"Expected 300 POs, got {len(purchase_orders)}.")
    expected_invoice_count = 400 + defect_distribution["Duplicate invoice"]
    if len(invoices) != expected_invoice_count:
        errors.append(
            f"Expected {expected_invoice_count} invoice rows including duplicate defects, "
            f"got {len(invoices)}."
        )
    if not (customers.loc[customers["region"] == SLOW_REGION, "historical_avg_days_to_pay"] > 20).all():
        errors.append("The designated slow-paying region does not have slow payment history.")

    check_fk(contracts, "customer_id", customers, "customer_id", "contracts.customer_id")
    check_fk(purchase_orders, "customer_id", customers, "customer_id", "purchase_orders.customer_id")
    check_fk(purchase_orders, "contract_id", contracts, "contract_id", "purchase_orders.contract_id")
    check_fk(po_lines, "po_id", purchase_orders, "po_id", "purchase_order_lines.po_id")
    check_fk(shipments, "po_id", purchase_orders, "po_id", "shipment_records.po_id")
    check_fk(shipments, "po_line_id", po_lines, "po_line_id", "shipment_records.po_line_id")
    check_fk(shipments, "customer_id", customers, "customer_id", "shipment_records.customer_id")
    check_fk(invoices, "customer_id", customers, "customer_id", "invoices.customer_id")
    check_fk(invoices, "po_id", purchase_orders, "po_id", "invoices.po_id")
    check_fk(invoices, "contract_id", contracts, "contract_id", "invoices.contract_id")
    check_fk(invoice_lines, "invoice_id", invoices, "invoice_id", "invoice_line_items.invoice_id")
    check_fk(invoice_lines, "po_line_id", po_lines, "po_line_id", "invoice_line_items.po_line_id")

    contract_customer = contracts.set_index("contract_id")["customer_id"]
    for po in po_rows:
        if contract_customer[po["contract_id"]] != po["customer_id"]:
            errors.append("A purchase order contract belongs to a different customer.")
            break

    po_customer = purchase_orders.set_index("po_id")["customer_id"]
    po_contract = purchase_orders.set_index("po_id")["contract_id"]
    for invoice in invoice_rows:
        if (
            invoice["customer_id"] != po_customer[invoice["po_id"]]
            or invoice["contract_id"] != po_contract[invoice["po_id"]]
        ):
            errors.append("Invoice customer or contract does not match its linked PO.")
            break
    if set(purchase_orders["po_id"]) - set(invoices["po_id"]):
        errors.append("One or more purchase orders have no linked invoice.")
    line_invoice_po = invoice_lines.merge(
        invoices[["invoice_id", "po_id"]], on="invoice_id", how="left"
    ).merge(po_lines[["po_line_id", "po_id"]], on="po_line_id", how="left", suffixes=("_invoice", "_line"))
    if not (line_invoice_po["po_id_invoice"] == line_invoice_po["po_id_line"]).all():
        errors.append("An invoice line references a PO line from a different PO.")

    line_quantity = shipments.groupby("po_line_id")["shipped_quantity"].sum()
    ordered_quantity = po_lines.set_index("po_line_id")["quantity"]
    if not line_quantity.reindex(ordered_quantity.index, fill_value=0).equals(ordered_quantity):
        errors.append("Shipment quantities do not sum to their PO line quantities.")
    shipment_po = shipments.merge(
        purchase_orders[["po_id", "customer_id"]],
        on="po_id",
        how="left",
        suffixes=("_shipment", "_po"),
    )
    if not (shipment_po["customer_id_shipment"] == shipment_po["customer_id_po"]).all():
        errors.append("A shipment customer does not match its linked PO.")
    shipment_line_po = shipments.merge(
        po_lines[["po_line_id", "po_id", "uom"]],
        on="po_line_id",
        how="left",
        suffixes=("_shipment", "_line"),
    )
    if not (
        (shipment_line_po["po_id_shipment"] == shipment_line_po["po_id_line"])
        & (shipment_line_po["uom_shipment"] == shipment_line_po["uom_line"])
    ).all():
        errors.append("A shipment PO or unit does not match its referenced PO line.")

    for po in po_rows:
        related_lines = po_lines_by_po.get(po["po_id"], [])
        subtotal = rounded_money(
            sum(Decimal(str(line["line_subtotal"])) for line in related_lines)
        )
        tax = rounded_money(
            sum(Decimal(str(line["tax_amount"])) for line in related_lines)
        )
        if (
            abs(subtotal - po["subtotal"]) > 0.001
            or abs(tax - po["tax_amount"]) > 0.001
            or abs(rounded_money(subtotal + tax) - po["total_amount"]) > 0.001
        ):
            errors.append(f"Incorrect purchase order totals for {po['po_id']}.")
            break
    for line in po_line_rows:
        expected_subtotal = rounded_money(line["quantity"] * line["unit_price"])
        expected_tax = tax_for(
            int(line["quantity"]),
            int(line["unit_price"]),
            Decimal(str(line["tax_rate"])),
        )
        if abs(expected_subtotal - line["line_subtotal"]) > 0.001 or abs(
            expected_tax - line["tax_amount"]
        ) > 0.001:
            errors.append(f"Incorrect PO line total for {line['po_line_id']}.")
            break

    contract_rows = records(contracts)
    contracts_by_id = {row["contract_id"]: row for row in contract_rows}
    purchase_orders_by_id = {row["po_id"]: row for row in po_rows}
    invoices_by_id = {row["invoice_id"]: row for row in invoice_rows}
    po_lines_by_id = {row["po_line_id"]: row for row in po_line_rows}
    invoice_line_by_id = {
        line["invoice_line_id"]: line for line in invoice_line_rows
    }
    duplicate_invoice_ids = set(
        label["invoice_id"]
        for label in label_rows
        if label["defect_label"] == "Duplicate invoice"
    )
    base_invoice_ids_by_po: dict[str, list[str]] = {}
    for invoice in invoice_rows:
        if invoice["invoice_id"] not in duplicate_invoice_ids:
            base_invoice_ids_by_po.setdefault(invoice["po_id"], []).append(
                invoice["invoice_id"]
            )
    for invoice_ids in base_invoice_ids_by_po.values():
        invoice_ids.sort()
    price_defect_line_ids = set(
        label["invoice_line_id"]
        for label in label_rows
        if label["defect_label"] == "Price mismatch"
    )
    quantity_defect_lines = [
        label
        for label in label_rows
        if label["defect_label"] == "Quantity over-billed"
    ]

    for invoice in invoice_rows:
        related_lines = invoice_lines_by_invoice.get(invoice["invoice_id"], [])
        subtotal = rounded_money(
            sum(Decimal(str(line["line_subtotal"])) for line in related_lines)
        )
        tax = rounded_money(
            sum(Decimal(str(line["tax_amount"])) for line in related_lines)
        )
        total = rounded_money(subtotal + tax + invoice["freight_amount"])
        if (
            abs(subtotal - invoice["subtotal"]) > 0.001
            or abs(tax - invoice["tax_amount"]) > 0.001
            or abs(total - invoice["total_amount"]) > 0.001
        ):
            errors.append(f"Incorrect invoice totals for {invoice['invoice_id']}.")
            break
        if not all(
            is_cent_amount(invoice[field])
            for field in ("freight_amount", "subtotal", "tax_amount", "total_amount")
        ):
            errors.append(f"Invoice amounts are not rounded to cents for {invoice['invoice_id']}.")
            break
    for line in invoice_line_rows:
        expected_subtotal = rounded_money(line["quantity"] * line["unit_price"])
        expected_tax = tax_for(
            int(line["quantity"]),
            int(line["unit_price"]),
            Decimal(str(line["tax_rate"])),
        )
        if abs(expected_subtotal - line["line_subtotal"]) > 0.001 or abs(
            expected_tax - line["tax_amount"]
        ) > 0.001 or abs(
            rounded_money(expected_subtotal + expected_tax) - line["line_total"]
        ) > 0.001:
            errors.append(f"Incorrect invoice line total for {line['invoice_line_id']}.")
            break
        source_line = po_lines_by_id[line["po_line_id"]]
        if any(
            line[field] != source_line[field]
            for field in ("product_id", "product_name", "uom", "tax_rate")
        ):
            errors.append(f"Invoice line product or tax data mismatch on {line['invoice_line_id']}.")
            break
        if line["invoice_line_id"] not in price_defect_line_ids and (
            line["unit_price"] != source_line["unit_price"]
        ):
            errors.append(f"Unlabelled price mismatch on {line['invoice_line_id']}.")
            break
        if not all(
            is_cent_amount(line[field])
            for field in ("unit_price", "line_subtotal", "tax_amount", "line_total")
        ):
            errors.append(f"Invoice line amounts are not rounded to cents for {line['invoice_line_id']}.")
            break

    wrong_terms_invoice_ids = {
        label["invoice_id"]
        for label in label_rows
        if label["defect_label"] == "Wrong payment terms"
    }
    freight_defect_invoice_ids = {
        label["invoice_id"]
        for label in label_rows
        if label["defect_label"] == "Freight charged when contract includes freight"
    }
    for invoice in invoice_rows:
        po = purchase_orders_by_id[invoice["po_id"]]
        contract = contracts_by_id[invoice["contract_id"]]
        if optional_text(invoice["acceptance_certificate_id"]) != optional_text(
            po["acceptance_certificate_id"]
        ):
            errors.append(f"Certificate reference mismatch on {invoice['invoice_id']}.")
            break
        expected_due_date = (
            date.fromisoformat(invoice["invoice_date"])
            + timedelta(days=int(invoice["payment_terms_days"]))
        ).isoformat()
        if invoice["due_date"] != expected_due_date:
            errors.append(f"Due date does not match terms on {invoice['invoice_id']}.")
            break

        if (
            invoice["payment_terms_days"] != contract["payment_terms_days"]
            and invoice["invoice_id"] not in wrong_terms_invoice_ids
        ):
            errors.append(f"Unlabelled payment-term mismatch on {invoice['invoice_id']}.")
            break
        if (
            contract["freight_included_in_price"]
            and invoice["freight_amount"] > 0
            and invoice["invoice_id"] not in freight_defect_invoice_ids
        ):
            errors.append(f"Unlabelled freight charge on {invoice['invoice_id']}.")
            break

    label_counts = {
        defect_label: sum(
            label["defect_label"] == defect_label for label in label_rows
        )
        for defect_label in DEFECT_LABELS
    }
    for defect_label, expected_count in defect_distribution.items():
        if label_counts.get(defect_label, 0) != expected_count:
            errors.append(
                f"Expected {expected_count} {defect_label} labels, "
                f"got {label_counts.get(defect_label, 0)}."
            )
    price_invoice_ids = {
        label["invoice_id"]
        for label in label_rows
        if label["defect_label"] == "Price mismatch"
    }
    quantity_invoice_ids = {
        label["invoice_id"]
        for label in label_rows
        if label["defect_label"] == "Quantity over-billed"
    }
    if (
        defect_distribution["Price mismatch"] > 0
        and defect_distribution["Quantity over-billed"] > 0
        and not price_invoice_ids.intersection(quantity_invoice_ids)
    ):
        errors.append("Price and quantity defects are expected to overlap on an invoice.")
    if {label["defect_label"] for label in label_rows} - set(DEFECT_LABELS):
        errors.append("Evaluation labels contain an unknown defect category.")
    if labels.duplicated(["invoice_id", "defect_label"]).any():
        errors.append("An invoice has duplicate labels for the same defect category.")
    if not labels["invoice_id"].isin(invoices["invoice_id"]).all():
        errors.append("Evaluation labels reference an unknown invoice.")
    if any(
        not optional_text(label["expected_correct_value"])
        or not optional_text(label["actual_incorrect_value"])
        for label in label_rows
    ):
        errors.append("Evaluation labels are missing expected or actual defect values.")
    agent_columns = {
        "defect_label",
        "reference_invoice_id",
        "expected_correct_value",
        "actual_incorrect_value",
        "defect_details",
    }
    if agent_columns.intersection(invoices.columns):
        errors.append("Ground-truth labels were exposed in the invoice table.")

    missing_certificate_ids: set[str] = set()
    for label in label_rows:
        invoice = invoices_by_id[label["invoice_id"]]
        contract = contracts_by_id[invoice["contract_id"]]
        po = purchase_orders_by_id[invoice["po_id"]]
        if label["defect_label"] == "Price mismatch":
            line = invoice_line_by_id.get(label["invoice_line_id"])
            source = po_lines_by_id.get(label["po_line_id"])
            if (
                line is None
                or source is None
                or line["invoice_id"] != label["invoice_id"]
                or line["po_line_id"] != label["po_line_id"]
                or line["unit_price"] == source["unit_price"]
                or money_text(source["unit_price"]) != label["expected_correct_value"]
                or money_text(line["unit_price"]) != label["actual_incorrect_value"]
                or label["field_name"] != "unit_price"
            ):
                errors.append(f"Price mismatch expected/actual values invalid for {label['invoice_id']}.")
        elif label["defect_label"] == "Quantity over-billed":
            line = invoice_line_by_id.get(label["invoice_line_id"])
            try:
                expected_quantity = int(label["expected_correct_value"])
                actual_quantity = int(label["actual_incorrect_value"])
            except ValueError:
                expected_quantity = actual_quantity = -1
            base_invoice_ids = base_invoice_ids_by_po.get(invoice["po_id"], [])
            if label["invoice_id"] in base_invoice_ids and label["po_line_id"] in po_lines_by_id:
                invoice_position = base_invoice_ids.index(label["invoice_id"])
                ordered_quantity = int(po_lines_by_id[label["po_line_id"]]["quantity"])
                if len(base_invoice_ids) == 1:
                    expected_allocation = ordered_quantity
                elif len(base_invoice_ids) == 2:
                    expected_allocation = (
                        ordered_quantity // 2
                        if invoice_position == 0
                        else ordered_quantity - ordered_quantity // 2
                    )
                else:
                    expected_allocation = -1
            else:
                expected_allocation = -1
            if (
                line is None
                or line["invoice_id"] != label["invoice_id"]
                or line["quantity"] != actual_quantity
                or actual_quantity <= expected_quantity
                or expected_quantity != expected_allocation
                or label["field_name"] != "quantity"
            ):
                errors.append(f"Quantity defect expected/actual values invalid for {label['invoice_id']}.")
        elif label["defect_label"] == "Freight charged when contract includes freight":
            if (
                not contract["freight_included_in_price"]
                or invoice["freight_amount"] <= 0
                or label["field_name"] != "freight_amount"
                or money_text(invoice["freight_amount"]) != label["actual_incorrect_value"]
                or label["expected_correct_value"] != "0.00"
            ):
                errors.append(f"Freight defect expected/actual values invalid for {label['invoice_id']}.")
        elif label["defect_label"] == "Missing acceptance certificate":
            if optional_text(po["acceptance_certificate_id"]) or optional_text(
                po["acceptance_certificate_path"]
            ) or label["expected_correct_value"] != f"AC-{invoice['po_id']}" or (
                label["actual_incorrect_value"] != "<missing>"
            ) or label["field_name"] != "acceptance_certificate_id":
                errors.append(f"Missing-certificate expected/actual values invalid for {label['invoice_id']}.")
            missing_certificate_ids.add(invoice["po_id"])
        elif label["defect_label"] == "Wrong payment terms":
            if (
                invoice["payment_terms_days"] == contract["payment_terms_days"]
                or label["field_name"] != "payment_terms_days"
                or label["expected_correct_value"]
                != f"{contract['payment_terms_days']} days"
                or label["actual_incorrect_value"]
                != f"{invoice['payment_terms_days']} days"
            ):
                errors.append(f"Payment-term expected/actual values invalid for {label['invoice_id']}.")
        elif label["defect_label"] == "Duplicate invoice":
            reference_id = optional_text(label["reference_invoice_id"])
            reference = invoices_by_id.get(reference_id)
            actual_number = optional_text(label["actual_incorrect_value"])
            if (
                reference is None
                or reference_id == label["invoice_id"]
                or reference["invoice_number"] != invoice["invoice_number"]
                or invoice["invoice_number"] != actual_number
                or label["expected_correct_value"] == actual_number
                or label["expected_correct_value"]
                in {row["invoice_number"] for row in invoice_rows}
                or label["field_name"] != "invoice_number"
            ):
                errors.append(f"Duplicate-invoice expected/actual values invalid for {label['invoice_id']}.")

    labeled_missing_pos = {
        invoices_by_id[label["invoice_id"]]["po_id"]
        for label in label_rows
        if label["defect_label"] == "Missing acceptance certificate"
    }
    actual_missing_pos = {
        po["po_id"]
        for po in po_rows
        if not optional_text(po["acceptance_certificate_id"])
    }
    if actual_missing_pos != missing_certificate_ids or labeled_missing_pos != missing_certificate_ids:
        errors.append("Missing-certificate POs do not match their evaluation labels.")

    duplicate_expected_rows: set[str] = set()
    for label in label_rows:
        if label["defect_label"] == "Duplicate invoice":
            duplicate_expected_rows.add(label["invoice_id"])
            duplicate_expected_rows.add(optional_text(label["reference_invoice_id"]))
    number_counts: dict[str, int] = {}
    for invoice in invoice_rows:
        number_counts[invoice["invoice_number"]] = (
            number_counts.get(invoice["invoice_number"], 0) + 1
        )
    actual_duplicate_rows = {
        invoice["invoice_id"]
        for invoice in invoice_rows
        if number_counts[invoice["invoice_number"]] > 1
    }
    if actual_duplicate_rows != duplicate_expected_rows:
        errors.append("Duplicate invoice numbers do not match duplicate-invoice labels.")

    expected_billed_quantities = {
        line["po_line_id"]: int(line["quantity"])
        for line in po_lines.to_dict("records")
    }
    for label in quantity_defect_lines:
        expected_billed_quantities[label["po_line_id"]] += (
            int(label["actual_incorrect_value"])
            - int(label["expected_correct_value"])
        )
    for duplicate_id in duplicate_invoice_ids:
        for line in invoice_lines_by_invoice.get(duplicate_id, []):
            expected_billed_quantities[line["po_line_id"]] += int(line["quantity"])
    actual_billed_quantities = invoice_lines.groupby("po_line_id")["quantity"].sum()
    for po_line_id, expected_quantity in expected_billed_quantities.items():
        if int(actual_billed_quantities.get(po_line_id, 0)) != expected_quantity:
            errors.append(
                f"Invoiced quantity mismatch for {po_line_id}; excess is not explained "
                "by labelled quantity or duplicate defects."
            )
            break

    for po in purchase_orders.to_dict("records"):
        certificate_id = optional_text(po["acceptance_certificate_id"])
        certificate_path = optional_text(po["acceptance_certificate_path"])
        if certificate_id:
            expected_id = f"AC-{po['po_id']}"
            expected_path = f"acceptance_certificates/{expected_id}.pdf"
            if (
                certificate_id != expected_id
                or certificate_path != expected_path
                or not (output_dir / certificate_path).is_file()
            ):
                errors.append(f"Acceptance certificate is missing for {po['po_id']}.")
                break
        elif certificate_path:
            errors.append(f"Certificate path exists without an ID for {po['po_id']}.")
            break
    expected_certificate_files = {
        f"AC-{po['po_id']}.pdf"
        for po in purchase_orders.to_dict("records")
        if optional_text(po["acceptance_certificate_id"])
    }
    actual_certificate_files = {
        path.name for path in (output_dir / "acceptance_certificates").glob("*.pdf")
    }
    if expected_certificate_files != actual_certificate_files:
        errors.append("Acceptance certificate files do not match the PO certificate references.")

    return errors


def write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False, encoding="utf-8", float_format="%.2f")


def generate(
    output_dir: Path,
    seed: int,
    defect_distribution: dict[str, int] | None = None,
) -> dict[str, int]:
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(
            f"Output directory is not empty; refusing to overwrite files: {output_dir}"
        )
    if defect_distribution is None:
        defect_distribution = DEFAULT_DEFECT_DISTRIBUTION.copy()
    rng = random.Random(seed)
    fake = Faker("en_IN")
    fake.seed_instance(seed)

    customer_rows = generate_customers(rng, fake)
    contract_rows = generate_contracts(customer_rows, rng)
    po_rows, po_line_rows, lines_by_po = generate_purchase_orders(
        customer_rows, contract_rows, rng
    )
    shipment_rows = generate_shipments(po_rows, lines_by_po, rng)
    invoice_rows, invoice_line_rows, label_rows = generate_invoices(
        po_rows, contract_rows, lines_by_po, rng, defect_distribution
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    customer_by_id = {row["customer_id"]: row for row in customer_rows}
    certificate_dir = output_dir / "acceptance_certificates"
    certificate_dir.mkdir(parents=True, exist_ok=True)
    for po in po_rows:
        if po["acceptance_certificate_id"]:
            create_certificate(
                certificate_dir / f"{po['acceptance_certificate_id']}.pdf",
                po["acceptance_certificate_id"],
                po,
                customer_by_id[po["customer_id"]],
                lines_by_po[po["po_id"]],
                fake,
            )

    tables = {
        "customers": pd.DataFrame(customer_rows),
        "purchase_orders": pd.DataFrame(po_rows),
        "purchase_order_lines": pd.DataFrame(po_line_rows),
        "invoices": pd.DataFrame(invoice_rows),
        "invoice_line_items": pd.DataFrame(invoice_line_rows),
        "shipment_records": pd.DataFrame(shipment_rows),
        "contracts": pd.DataFrame(contract_rows),
        "evaluation/ground_truth_labels": pd.DataFrame(
            label_rows,
            columns=(
                "invoice_id",
                "defect_label",
                "reference_invoice_id",
                "invoice_line_id",
                "po_line_id",
                "field_name",
                "expected_correct_value",
                "actual_incorrect_value",
                "defect_details",
            ),
        ),
    }
    for name, frame in tables.items():
        write_csv(frame, output_dir / f"{name}.csv")

    persisted_tables = {
        name: pd.read_csv(output_dir / f"{name}.csv")
        for name in tables
    }
    errors = validate_dataset(
        persisted_tables["customers"],
        persisted_tables["contracts"],
        persisted_tables["purchase_orders"],
        persisted_tables["purchase_order_lines"],
        persisted_tables["shipment_records"],
        persisted_tables["invoices"],
        persisted_tables["invoice_line_items"],
        persisted_tables["evaluation/ground_truth_labels"],
        output_dir,
        defect_distribution,
    )
    expected_csv_paths = {
        "customers.csv",
        "purchase_orders.csv",
        "purchase_order_lines.csv",
        "invoices.csv",
        "invoice_line_items.csv",
        "shipment_records.csv",
        "contracts.csv",
        "evaluation/ground_truth_labels.csv",
    }
    actual_csv_paths = {
        path.relative_to(output_dir).as_posix()
        for path in output_dir.rglob("*.csv")
    }
    if actual_csv_paths != expected_csv_paths:
        errors.append("Generated CSV file set does not match the expected schema.")
    print(f"Output directory: {output_dir}")
    print(f"Random seed: {seed}")
    for name, frame in tables.items():
        print(f"{name.replace('/', '_')}: {len(frame)} records")
    print(f"acceptance_certificates: {len(list(certificate_dir.glob('*.pdf')))} PDFs")
    for defect_label in DEFECT_LABELS:
        defect_count = sum(
            label["defect_label"] == defect_label for label in label_rows
        )
        print(f"defects[{defect_label}]: {defect_count}")
    print(f"defective_invoices: {len({label['invoice_id'] for label in label_rows})}")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        raise RuntimeError(f"Dataset validation failed with {len(errors)} error(s).")
    print("Validation: passed (0 errors)")
    return {name: len(frame) for name, frame in tables.items()}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data")
    parser.add_argument(
        "--defect-distribution",
        help=(
            "JSON object or path to a JSON file mapping defect labels to "
            "non-negative counts. Omitted labels are set to zero."
        ),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        defect_distribution = parse_defect_distribution(args.defect_distribution)
        generate(args.output_dir.resolve(), args.seed, defect_distribution)
    except (FileExistsError, OSError, ValueError, RuntimeError) as error:
        print(f"Generation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
