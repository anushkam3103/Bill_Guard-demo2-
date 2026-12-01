"""Generate a deterministic, wholly fictional order-to-cash dataset."""

import argparse
import csv
import json
import random
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

SEED = 20261123
CUSTOMER_COUNT = 15
PO_COUNT = 300
INVOICE_COUNT = 400
DEFECT_COUNTS = {
    "price_mismatch": 60,
    "quantity_overbilled": 60,
    "freight_when_included": 60,
    "missing_acceptance": 60,
    "wrong_payment_terms": 60,
    "duplicate_invoice": 20,
}

NAMES = [
    "Northstar Fabrication",
    "Cedar Ridge Equipment",
    "Atlas Process Systems",
    "Meridian Industrial Works",
    "Bluewater Components",
    "Summit Packaging",
    "Redwood Machine Group",
    "Keystone Materials",
    "Silverline Manufacturing",
    "Pioneer Assembly",
    "Harbor Point Industries",
    "Cobalt Production",
    "Granite Peak Systems",
    "Evergreen Heavy Equipment",
    "Frontier Motion",
]
PRODUCTS = [
    ("MX-100 drive assembly", "each", Decimal("1450.00")),
    ("industrial control module", "each", Decimal("825.50")),
    ("hydraulic pump unit", "each", Decimal("2190.00")),
    ("precision sensor kit", "box", Decimal("375.25")),
    ("conveyor belt section", "meter", Decimal("92.75")),
    ("protective enclosure", "each", Decimal("610.00")),
]
REGIONS = ["North", "Central", "South"]
TERMS = ["Net 30", "Net 45", "Net 60"]
REPLIES = [
    (
        "dispute",
        "We dispute invoice {invoice_number}. Please review the signed delivery record.",
    ),
    ("promise_to_pay", "We expect to pay invoice {invoice_number} on {promise_date}."),
    ("already_paid", "Invoice {invoice_number} was paid yesterday. Please confirm receipt."),
    (
        "query",
        "Could you send us the acceptance certificate and shipment reference for {invoice_number}?",
    ),
]


def _json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _pdf(path: Path, lines: list[str]) -> None:
    """Write a small valid one-page PDF without adding a generation dependency."""
    path.parent.mkdir(parents=True, exist_ok=True)
    escaped = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    commands = ["BT", "/F1 11 Tf", "50 760 Td"]
    for index, line in enumerate(escaped):
        if index:
            commands.append("0 -18 Td")
        commands.append(f"({line}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("latin-1", errors="replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    document = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(document))
        document.extend(f"{number} 0 obj\n".encode())
        document.extend(body)
        document.extend(b"\nendobj\n")
    xref_offset = len(document)
    document.extend(f"xref\n0 {len(offsets)}\n".encode())
    document.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        document.extend(f"{offset:010d} 00000 n \n".encode())
    document.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
        ).encode()
    )
    path.write_bytes(document)


def generate(output: Path, seed: int = SEED) -> dict[str, Any]:
    rng = random.Random(seed)
    output.mkdir(parents=True, exist_ok=True)
    today = date.today()
    customers = []
    for index, name in enumerate(NAMES, start=1):
        region = REGIONS[(index - 1) // 5]
        delays = (
            [rng.randint(38, 78) for _ in range(8)]
            if region == "South"
            else [rng.randint(2, 34) for _ in range(8)]
        )
        customers.append(
            {
                "customer_id": f"CUST-{index:03d}",
                "name": name,
                "region": region,
                "payment_history": delays,
                "dso_days": round(sum(delays) / len(delays)),
                "slow_payer_region": region == "South",
                "contract_file": f"contracts/CUST-{index:03d}.txt",
            }
        )

    customer_by_id = {row["customer_id"]: row for row in customers}
    purchase_orders = []
    for index in range(1, PO_COUNT + 1):
        customer_id = f"CUST-{((index - 1) % CUSTOMER_COUNT) + 1:03d}"
        product, unit, price = rng.choice(PRODUCTS)
        quantity = Decimal(rng.randint(1, 25))
        terms = rng.choice(TERMS)
        purchase_orders.append(
            {
                "po_number": f"PO-{index:05d}",
                "customer_id": customer_id,
                "terms": terms,
                "currency": "USD",
                "freight_included": index % 4 == 0,
                "lines": [
                    {
                        "description": product,
                        "quantity": str(quantity),
                        "unit": unit,
                        "unit_price": str(price),
                        "amount": str((quantity * price).quantize(Decimal("0.01"))),
                    }
                ],
                "contract_reference": f"CON-{customer_id}",
            }
        )

    train_count = int(INVOICE_COUNT * 0.8)
    test_count = INVOICE_COUNT - train_count
    train_labels = [
        label for label, amount in DEFECT_COUNTS.items() for _ in range(int(amount * 0.8))
    ]
    train_labels.extend(["none"] * (train_count - len(train_labels)))
    test_labels = [
        label for label, amount in DEFECT_COUNTS.items() for _ in range(amount - int(amount * 0.8))
    ]
    test_labels.extend(["none"] * (test_count - len(test_labels)))
    rng.shuffle(train_labels)
    rng.shuffle(test_labels)
    labels = train_labels + test_labels
    demo_index = 40
    if labels[demo_index] != "none":
        clean_index = next(index for index in range(train_count) if labels[index] == "none")
        labels[clean_index], labels[demo_index] = labels[demo_index], "none"
    for start, end in ((0, train_count), (train_count, INVOICE_COUNT)):
        for index in range(start, min(start + 15, end)):
            if labels[index] != "duplicate_invoice":
                continue
            replacement = next(
                candidate
                for candidate in range(start + 15, end)
                if labels[candidate] != "duplicate_invoice" and candidate != demo_index
            )
            labels[index], labels[replacement] = labels[replacement], "duplicate_invoice"

    def po_index_for(invoice_index: int) -> int:
        if invoice_index < train_count:
            return invoice_index % 240
        return 240 + ((invoice_index - train_count) % 60)

    for start, end in ((0, train_count), (train_count, INVOICE_COUNT)):
        incompatible = [
            index
            for index in range(start, end)
            if labels[index] == "freight_when_included"
            and not purchase_orders[po_index_for(index)]["freight_included"]
        ]
        compatible = [
            index
            for index in range(start, end)
            if labels[index] != "freight_when_included"
            and purchase_orders[po_index_for(index)]["freight_included"]
        ]
        for source, target in zip(incompatible, compatible):
            labels[source], labels[target] = labels[target], labels[source]

    invoices = []
    shipments = []
    acceptances = []
    acceptance_root = output / "evidence" / "acceptances"

    for zero_index, label in enumerate(labels):
        index = zero_index + 1
        po = purchase_orders[po_index_for(zero_index)]
        split_start = 0 if zero_index < train_count else train_count
        split_end = train_count if zero_index < train_count else INVOICE_COUNT
        same_customer_indices = [
            candidate
            for candidate in range(split_start, split_end)
            if candidate < zero_index
            and purchase_orders[po_index_for(candidate)]["customer_id"] == po["customer_id"]
        ]
        invoice_date = today - timedelta(days=rng.randint(1, 180))
        due_days = int(po["terms"].split()[1])
        due_date = invoice_date + timedelta(days=due_days)
        if zero_index == demo_index and label == "none":
            invoice_date = today - timedelta(days=due_days + 60)
            due_date = today - timedelta(days=60)
        po_line = po["lines"][0]
        quantity = Decimal(po_line["quantity"])
        price = Decimal(po_line["unit_price"])
        freight = Decimal("0.00")
        invoice_terms = po["terms"]
        acceptance_received = True
        invoice_number = f"INV-{index:05d}"
        if label == "price_mismatch":
            price += Decimal("37.25")
        elif label == "quantity_overbilled":
            quantity += Decimal("2")
        elif label == "freight_when_included":
            freight = Decimal("185.00")
        elif label == "missing_acceptance":
            acceptance_received = False
        elif label == "wrong_payment_terms":
            invoice_terms = "Net 90" if po["terms"] != "Net 90" else "Net 120"
        elif label == "duplicate_invoice":
            prior_index = rng.choice(same_customer_indices)
            invoice_number = f"INV-{prior_index + 1:05d}"

        amount = (quantity * price).quantize(Decimal("0.01"))
        total = (amount + freight).quantize(Decimal("0.01"))
        shipment_id = f"SHIP-{index:05d}"
        acceptance_id = f"ACC-{index:05d}" if acceptance_received else None
        invoice = {
            "invoice_id": f"INVOICE-{index:05d}",
            "customer_id": po["customer_id"],
            "invoice_number": invoice_number,
            "invoice_date": invoice_date.isoformat(),
            "due_date": due_date.isoformat(),
            "currency": "USD",
            "payment_terms": invoice_terms,
            "po_number": po["po_number"],
            "lines": [
                {
                    "description": po_line["description"],
                    "quantity": str(quantity),
                    "unit": po_line["unit"],
                    "unit_price": str(price),
                    "amount": str(amount),
                }
            ],
            "freight": str(freight),
            "stated_total": str(total),
            "shipment_id": shipment_id,
            "acceptance_id": acceptance_id,
            "acceptance_received": acceptance_received,
            "defect_label": label,
            "ground_truth": {
                "is_defective": label != "none",
                "defect": label,
                "expected_total": str(
                    (
                        Decimal(po_line["quantity"]) * Decimal(po_line["unit_price"])
                        + (Decimal("0.00") if po["freight_included"] else freight)
                    ).quantize(Decimal("0.01"))
                ),
                "expected_terms": po["terms"],
            },
        }
        invoices.append(invoice)
        shipments.append(
            {
                "shipment_id": shipment_id,
                "po_number": po["po_number"],
                "invoice_id": invoice["invoice_id"],
                "lines": [
                    {
                        "description": po_line["description"],
                        "quantity": po_line["quantity"],
                        "unit": po_line["unit"],
                    }
                ],
                "shipped_date": (invoice_date - timedelta(days=2)).isoformat(),
            }
        )
        if acceptance_received:
            acceptances.append(
                {
                    "acceptance_id": acceptance_id,
                    "invoice_id": invoice["invoice_id"],
                    "signed": True,
                    "document_path": f"evidence/acceptances/{acceptance_id}.pdf",
                }
            )
            _pdf(
                acceptance_root / f"{acceptance_id}.pdf",
                [
                    "SYNTHETIC ACCEPTANCE CERTIFICATE - NOT A REAL CUSTOMER DOCUMENT",
                    f"Certificate: {acceptance_id}",
                    f"Invoice: {invoice['invoice_id']}",
                    f"Customer: {customer_by_id[po['customer_id']]['name']}",
                    f"PO: {po['po_number']}",
                    f"Accepted: {invoice_date.isoformat()}",
                    "Authorized signature: Synthetic Signatory",
                ],
            )

    replies = []
    reply_kinds = Counter()
    for index, invoice in enumerate(invoices[::8], start=1):
        kind, template = REPLIES[(index - 1) % len(REPLIES)]
        promise_date = today + timedelta(days=rng.randint(2, 14))
        text = template.format(
            invoice_number=invoice["invoice_number"], promise_date=promise_date.isoformat()
        )
        replies.append(
            {
                "reply_id": f"REPLY-{index:04d}",
                "customer_id": invoice["customer_id"],
                "invoice_id": invoice["invoice_id"],
                "text": text,
                "received_at": datetime.now(UTC).isoformat(),
                "ground_truth": {
                    "classification": kind,
                    "promise_date": promise_date.isoformat() if kind == "promise_to_pay" else None,
                },
            }
        )
        reply_kinds[kind] += 1
    train_replies = replies[:40]
    test_replies = replies[40:]

    for customer in customers:
        terms = sorted(
            {po["terms"] for po in purchase_orders if po["customer_id"] == customer["customer_id"]}
        )
        _write_contract(output / "contracts" / f"{customer['customer_id']}.txt", customer, terms)

    train_rows = invoices[:train_count]
    test_rows = invoices[train_count:]
    test_inputs = [
        {key: value for key, value in row.items() if key not in {"defect_label", "ground_truth"}}
        for row in test_rows
    ]
    _json(output / "customers.json", customers)
    _json(output / "purchase_orders.json", purchase_orders)
    _json(output / "shipments.json", shipments)
    _json(output / "acceptances.json", acceptances)
    _json(output / "train" / "invoices.json", train_rows)
    _json(output / "test" / "invoices.json", test_inputs)
    _json(output / "train" / "replies.json", train_replies)
    _json(
        output / "test" / "replies.json",
        [
            {key: value for key, value in row.items() if key != "ground_truth"}
            for row in test_replies
        ],
    )
    _write_labels_csv(output / "train" / "labels.csv", train_rows)
    _write_labels_csv(output / "test" / "labels.csv", test_rows)
    _write_reply_labels_csv(output / "train" / "reply_labels.csv", train_replies)
    _write_reply_labels_csv(output / "test" / "reply_labels.csv", test_replies)
    _json(
        output / "manifest.json",
        {
            "seed": seed,
            "generated_on": today.isoformat(),
            "customers": len(customers),
            "purchase_orders": len(purchase_orders),
            "invoices": len(invoices),
            "shipment_records": len(shipments),
            "acceptance_certificates": len(acceptances),
            "customer_replies": len(replies),
            "train_invoices": len(train_rows),
            "test_invoices": len(test_rows),
            "defect_counts": dict(Counter(row["defect_label"] for row in invoices)),
            "train_defect_counts": dict(Counter(row["defect_label"] for row in train_rows)),
            "test_defect_counts": dict(Counter(row["defect_label"] for row in test_rows)),
            "reply_counts": dict(reply_kinds),
            "regions": dict(Counter(row["region"] for row in customers)),
            "notes": [
                "Entirely fictional and deterministically generated; no production/customer data.",
                "The South region is seeded with slower historical payment delays.",
                "The app seeds train/invoices.json only; test inputs have no labels.",
                "Training and held-out invoices reference disjoint PO groups.",
                "Held-out invoice and reply labels are separate and reserved for evaluation only.",
                "Certificate PDFs are synthetic; missing-acceptance cases have no PDF.",
                "Duplicate invoices reuse an invoice number to provide a labeled duplicate case.",
            ],
        },
    )
    return json.loads((output / "manifest.json").read_text(encoding="utf-8"))


def _write_contract(path: Path, customer: dict[str, Any], terms: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        "SYNTHETIC CONTRACT SUMMARY - NOT A REAL AGREEMENT\n"
        f"Customer: {customer['name']} ({customer['customer_id']})\n"
        f"Region: {customer['region']}\n"
        f"Payment terms applicable to purchase orders: {', '.join(terms)}\n"
        "Freight: Included only where the purchase order explicitly says freight_included=true.\n"
        "Unit pricing: The signed purchase order line is authoritative for unit price and unit.\n"
        "Shipment and acceptance: Release requires shipment evidence and signed acceptance.\n"
    )
    path.write_text(text, encoding="utf-8")


def _write_labels_csv(path: Path, invoices: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "invoice_id",
                "invoice_number",
                "customer_id",
                "po_number",
                "defect_label",
                "is_defective",
                "expected_total",
                "expected_terms",
            ],
        )
        writer.writeheader()
        for row in invoices:
            writer.writerow(
                {
                    "invoice_id": row["invoice_id"],
                    "invoice_number": row["invoice_number"],
                    "customer_id": row["customer_id"],
                    "po_number": row["po_number"],
                    "defect_label": row["defect_label"],
                    "is_defective": row["ground_truth"]["is_defective"],
                    "expected_total": row["ground_truth"]["expected_total"],
                    "expected_terms": row["ground_truth"]["expected_terms"],
                }
            )


def _write_reply_labels_csv(path: Path, replies: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["reply_id", "classification", "promise_date"])
        writer.writeheader()
        for row in replies:
            writer.writerow(
                {
                    "reply_id": row["reply_id"],
                    "classification": row["ground_truth"]["classification"],
                    "promise_date": row["ground_truth"]["promise_date"] or "",
                }
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/generated"))
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    print(json.dumps(generate(args.output, args.seed), indent=2))


if __name__ == "__main__":
    main()
