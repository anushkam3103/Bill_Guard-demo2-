import csv
import json
from datetime import UTC, date
from decimal import Decimal
from pathlib import Path

from app.agents.mock_agent import MockAgent


# run the test data through the same mock agents and measure how well they perform.
def evaluate(directory: Path = Path("data/generated")) -> dict:
    invoices = json.loads((directory / "test" / "invoices.json").read_text(encoding="utf-8"))
    purchase_orders = {
        row["po_number"]: row
        # go through each item one at a time.
        for row in json.loads((directory / "purchase_orders.json").read_text(encoding="utf-8"))
    }
    customers = {
        row["customer_id"]: row
        # go through each item one at a time.
        for row in json.loads((directory / "customers.json").read_text(encoding="utf-8"))
    }
    shipments = {
        row["shipment_id"]: row
        # go through each item one at a time.
        for row in json.loads((directory / "shipments.json").read_text(encoding="utf-8"))
    }
    acceptances = {
        row["acceptance_id"]: row
        # go through each item one at a time.
        for row in json.loads((directory / "acceptances.json").read_text(encoding="utf-8"))
    }
    # open this resource and let the context manager close or clean it up afterward.
    with (directory / "test" / "labels.csv").open(newline="", encoding="utf-8") as file:
        labels = {row["invoice_id"]: row for row in csv.DictReader(file)}
    with (directory / "test" / "reply_labels.csv").open(newline="", encoding="utf-8") as file:
        reply_labels = {row["reply_id"]: row["classification"] for row in csv.DictReader(file)}

    seen_invoice_numbers = set()
    predictions = []
    numeric_variance_cases = 0
    numeric_variance_correct = 0
    agent = MockAgent()
    # go through each item one at a time.
    for invoice in invoices:
        duplicate_key = (invoice["customer_id"], invoice["invoice_number"])
        duplicate = duplicate_key in seen_invoice_numbers
        seen_invoice_numbers.add(duplicate_key)
        record = {
            **invoice,
            "po": {
                **purchase_orders[invoice["po_number"]],
                "lines": purchase_orders[invoice["po_number"]]["lines"],
            },
            "shipment": shipments.get(invoice["shipment_id"]),
            "acceptance": acceptances.get(invoice.get("acceptance_id")),
            "labels": ["duplicate_invoice"] if duplicate else [],
            "customer": customers[invoice["customer_id"]],
        }
        result = agent.prebill(record)
        truth = labels[invoice["invoice_id"]]
        actual_defect = truth["defect_label"] != "none"
        predicted_defect = result.decision != "passed"
        predictions.append((actual_defect, predicted_defect))

        expected_amount = _expected_numeric_variance(invoice, record["po"], truth["defect_label"])
        # check this condition before deciding what to do next.
        if expected_amount is not None:
            numeric_variance_cases += 1
            actual = next(
                (item.amount for item in result.variances if item.code == truth["defect_label"]),
                Decimal("0.00"),
            )
            # check whether this value matches what I need here.
            if Decimal(actual).quantize(Decimal("0.01")) == expected_amount:
                numeric_variance_correct += 1

    true_positive = sum(actual and predicted for actual, predicted in predictions)
    false_negative = sum(actual and not predicted for actual, predicted in predictions)
    false_positive = sum(not actual and predicted for actual, predicted in predictions)
    defect_total = true_positive + false_negative
    clean_total = len(predictions) - defect_total
    collection_records = []
    # go through each item one at a time.
    for invoice in invoices:
        overdue = max(0, (date.today() - date.fromisoformat(invoice["due_date"])).days)
        customer = customers[invoice["customer_id"]]
        collection_records.append(
            {
                "invoice_id": invoice["invoice_id"],
                "customer_id": invoice["customer_id"],
                "customer_name": customer["name"],
                "region": customer["region"],
                "due_date": date.fromisoformat(invoice["due_date"]),
                "days_overdue": overdue,
                "payment_history": customer["payment_history"],
                "state": {},
                "stated_total": invoice["stated_total"],
                "last_action": None,
                "last_draft_status": None,
                "last_draft_at": None,
            }
        )
    collection_outputs = agent.collection_drafts(collection_records)
    collection_by_invoice = {row.invoice_id: row for row in collection_outputs}
    aging_exact = 0
    aging_count = 0
    dso_exact = 0
    dso_count = 0
    # go through each item one at a time.
    for row in collection_records:
        #check this condition before deciding what to do next.
        if row["days_overdue"] <= 0:
            continue
        output = collection_by_invoice.get(row["invoice_id"])
        # check for missing data before continuing.
        if output is None:
            continue
        aging_exact += output.ageing_bucket == _ageing_bucket(row["days_overdue"])
        aging_count += 1
        expected_dso = customers[row["customer_id"]]["dso_days"]
        dso_exact += output.dso_days == expected_dso
        dso_count += 1

    reply_inputs = json.loads((directory / "test" / "replies.json").read_text(encoding="utf-8"))
    reply_correct = 0
    # go through each item one at a time.
    for reply in reply_inputs:
        from datetime import datetime

        from app.domain.models import CustomerReply

        classified = agent.classify_reply(
            CustomerReply(
                reply_id=reply["reply_id"],
                customer_id=reply["customer_id"],
                invoice_id=reply["invoice_id"],
                text=reply["text"],
                received_at=datetime.fromisoformat(reply["received_at"]).astimezone(UTC),
            )
        )
        reply_correct += classified.classification.value == reply_labels[reply["reply_id"]]

    return {
        "test_invoices": len(invoices),
        "defect_catch_rate": round(true_positive / max(defect_total, 1), 4),
        "false_flag_rate": round(false_positive / max(clean_total, 1), 4),
        "numeric_variance_accuracy_to_cent": round(
            numeric_variance_correct / max(numeric_variance_cases, 1), 4
        ),
        "numeric_variance_cases": numeric_variance_cases,
        "ageing_bucket_accuracy": round(aging_exact / max(aging_count, 1), 4),
        "ageing_cases": aging_count,
        "dso_accuracy": round(dso_exact / max(dso_count, 1), 4),
        "dso_cases": dso_count,
        "reply_classification_accuracy": round(reply_correct / max(len(reply_inputs), 1), 4),
        "test_replies": len(reply_inputs),
        "autonomy_rate": "Not measured in the deterministic demo harness.",
        "cost_per_invoice": (
            "Not measured in mock mode; record model tokens and Azure price in ADK mode."
        ),
        "notes": [
            "Held-out labels are read only by this evaluation module, not by the API seed path.",
            "DSO uses the synthetic dataset's payment-history average as its declared proxy.",
            "Ageing bucket boundaries are 1-30, 31-60, 61-90, and 90+ overdue days.",
        ],
    }


# calculate what the numeric variance should be for each defect type.
def _expected_numeric_variance(invoice: dict, po: dict, defect: str) -> Decimal | None:
    po_line = po["lines"][0]
    invoice_line = invoice["lines"][0]
    # check whether this value matches what I need here.
    if defect == "price_mismatch":
        return (Decimal(invoice_line["unit_price"]) - Decimal(po_line["unit_price"])) * Decimal(
            invoice_line["quantity"]
        )
    # check whether this value matches what I need here.
    if defect == "quantity_overbilled":
        return (Decimal(invoice_line["quantity"]) - Decimal(po_line["quantity"])) * Decimal(
            po_line["unit_price"]
        )
    # check whether this value matches what I need here.
    if defect == "freight_when_included":
        return Decimal(invoice["freight"])
    return None


# put overdue days into the same ageing bucket used in the collections logic.
def _ageing_bucket(days_overdue: int) -> str:
    # check this condition before deciding what to do next.
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    # check this condition before deciding what to do next.
    if days_overdue <= 90:
        return "61-90"
    return "90+"


# check whether this value matches what I need here.
if __name__ == "__main__":
    report = evaluate()
    report_path = Path("data/generated/evaluation_report.json")
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
