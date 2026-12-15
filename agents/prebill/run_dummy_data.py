"""Run the pre-bill LLM agent on the dummy data in data/generated.

See one input record (no model needed):
    python -m agents.prebill.run_dummy_data --show INVOICE-00001
Score the model on the first 10 invoices (needs LLM_* settings):
    python -m agents.prebill.run_dummy_data --limit 10
"""

import argparse
import csv
import json
import re
from decimal import Decimal
from pathlib import Path

from agents.prebill.llm_agent import LLMPrebillAgent

DATA = Path("data/generated")
ANSWERS = {"defect_label", "ground_truth"}  # never shown to the model


def read(name: str):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def pdf_text(path: Path) -> str:
    """Read text from the simple PDFs made by our generator only."""
    if not path.exists():
        return ""
    found = re.findall(r"\((.*)\) Tj", path.read_bytes().decode("latin-1"))
    return "\n".join(found)


def load_records(split: str) -> list[dict]:
    invoices = [
        {k: v for k, v in row.items() if k not in ANSWERS}
        for row in read(f"{split}/invoices.json")
    ]
    orders = {row["po_number"]: row for row in read("purchase_orders.json")}
    shipments = {row["shipment_id"]: row for row in read("shipments.json")}
    acceptances = {row["acceptance_id"]: row for row in read("acceptances.json")}
    records = []
    for invoice in invoices:
        acceptance = acceptances.get(invoice["acceptance_id"])
        if acceptance:
            text = pdf_text(DATA / acceptance["document_path"])
            acceptance = {**acceptance, "certificate_text": text}
        contract = DATA / "contracts" / f"{invoice['customer_id']}.txt"
        records.append({
            **invoice,
            "po": orders.get(invoice["po_number"]),
            "shipment": shipments.get(invoice["shipment_id"]),
            "acceptance": acceptance,
            "contract_text": contract.read_text(encoding="utf-8"),
            "related_invoices": [
                other for other in invoices
                if other["invoice_id"] != invoice["invoice_id"]
                and (other["po_number"] == invoice["po_number"]
                     or (other["customer_id"] == invoice["customer_id"]
                         and other["invoice_number"] == invoice["invoice_number"]))
            ],
        })
    return records


def load_labels(split: str) -> dict[str, dict]:
    with (DATA / split / "labels.csv").open(encoding="utf-8") as file:
        return {row["invoice_id"]: row for row in csv.DictReader(file)}


def score(records: list[dict], labels: dict[str, dict], agent) -> dict:
    counts = {"checked": 0, "held_for_review": 0, "defects": 0, "caught": 0,
              "clean": 0, "false_flags": 0, "exact_total": 0}
    for record in records:
        result = agent.run(record)
        label = labels[record["invoice_id"]]
        codes = {item.code for item in result.variances}
        counts["checked"] += 1
        if result.decision == "needs_review":
            counts["held_for_review"] += 1
        if label["defect_label"] == "none":
            counts["clean"] += 1
            counts["false_flags"] += result.decision == "flagged"
        else:
            counts["defects"] += 1
            counts["caught"] += label["defect_label"] in codes
        counts["exact_total"] += result.calculated_total == Decimal(label["expected_total"])
        print(record["invoice_id"], label["defect_label"], "->", result.decision, sorted(codes))
    return counts


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["train", "test"], default="train")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--show", help="print one invoice's input record")
    args = parser.parse_args()
    records = load_records(args.split)
    if args.show:
        print(json.dumps(next(r for r in records if r["invoice_id"] == args.show), indent=2))
        return
    counts = score(records[: args.limit], load_labels(args.split), LLMPrebillAgent())
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
