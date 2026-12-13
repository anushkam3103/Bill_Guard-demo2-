"""Run the collections workflow on held-out customers and write its scorecard."""

import argparse
import csv
import json
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from agents.collections.collections_runner import (
    CollectionsRunner,
    CollectionsRunnerError,
    DailySweepResult,
)
from agents.collections.draft_store import DraftStore
from agents.collections.llm_client import LLMError
from agents.collections.payment_tracker import PaymentTracker
from app.config import DATA_DIR
from scripts.generate_collections_data import AS_OF


class EvaluationError(Exception):
    """Held-out evaluation data is missing or inconsistent."""


def _read_csv(path: Path, required: tuple[str, ...]) -> list[dict[str, str]]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            if reader.fieldnames is None:
                raise EvaluationError(f"{path.name} has no header row")
            missing = set(required) - set(reader.fieldnames)
            if missing:
                raise EvaluationError(
                    f"{path.name} is missing columns: {', '.join(sorted(missing))}"
                )
            return list(reader)
    except FileNotFoundError as exc:
        raise EvaluationError(f"Required evaluation file is missing: {path.name}") from exc
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise EvaluationError(f"Could not read evaluation file: {path.name}") from exc


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _mae(values: list[Decimal]) -> float | None:
    if not values:
        return None
    return round(float(sum(values, Decimal(0)) / len(values)), 4)


def build_evaluation_report(
    result: DailySweepResult,
    data_dir: Path,
    customer_ids: set[str],
    usage_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare agent outputs with labels after the held-out run has finished."""
    evaluation_dir = data_dir / "evaluation"
    ageing_truth = [
        row
        for row in _read_csv(
            evaluation_dir / "ground_truth_ageing.csv",
            ("invoice_id", "customer_id", "amount_outstanding", "days_overdue", "ageing_bucket"),
        )
        if row["customer_id"] in customer_ids
    ]
    dso_truth = [
        row
        for row in _read_csv(
            evaluation_dir / "ground_truth_dso.csv",
            ("customer_id", "total_outstanding", "dso_days"),
        )
        if row["customer_id"] in customer_ids
        and Decimal(row["total_outstanding"]) > 0
    ]
    group_truth = [
        row
        for row in _read_csv(
            evaluation_dir / "ground_truth_dso_group.csv",
            ("region", "split", "total_outstanding", "dso_days"),
        )
        if row.get("split") == "test"
    ]
    reply_truth = [
        row
        for row in _read_csv(
            data_dir / "customer_replies.csv",
            ("reply_id", "customer_id", "true_category", "true_promised_date", "split"),
        )
        if row["customer_id"] in customer_ids and row["split"] == "test"
    ]

    predicted_ageing = {}
    predicted_dso = {}
    for customer_id, outcome in result.customer_outcomes.items():
        if outcome.assessment is None:
            continue
        predicted_dso[customer_id] = outcome.assessment.dso_days
        for invoice in outcome.assessment.invoices:
            predicted_ageing[invoice.invoice_id] = invoice

    age_correct = 0
    bucket_correct = 0
    amount_correct = 0
    overdue_errors = []
    for truth in ageing_truth:
        prediction = predicted_ageing.get(truth["invoice_id"])
        if prediction is None:
            continue
        expected_days = int(truth["days_overdue"])
        expected_amount = Decimal(truth["amount_outstanding"])
        if prediction.days_overdue == expected_days:
            overdue_errors.append(Decimal(0))
        else:
            overdue_errors.append(Decimal(abs(prediction.days_overdue - expected_days)))
        age_correct += int(
            prediction.days_overdue == expected_days
            and prediction.ageing_bucket.value == truth["ageing_bucket"]
        )
        bucket_correct += int(prediction.ageing_bucket.value == truth["ageing_bucket"])
        amount_correct += int(
            abs(prediction.amount_outstanding - expected_amount) <= Decimal("0.01")
        )

    dso_differences = []
    dso_within_cent = 0
    for truth in dso_truth:
        prediction = predicted_dso.get(truth["customer_id"])
        if prediction is None:
            continue
        difference = abs(prediction - Decimal(truth["dso_days"]))
        dso_differences.append(difference)
        dso_within_cent += int(difference <= Decimal("0.01"))

    predicted_groups = {
        region: outcome.assessment
        for region, outcome in result.group_outcomes.items()
        if outcome.assessment is not None
    }
    group_differences = []
    group_within_cent = 0
    for truth in group_truth:
        prediction = predicted_groups.get(truth["region"])
        if prediction is None:
            continue
        difference = abs(prediction.dso_days - Decimal(truth["dso_days"]))
        group_differences.append(difference)
        group_within_cent += int(difference <= Decimal("0.01"))

    reply_predictions = {
        outcome.reply_id: outcome.classification
        for outcome in result.reply_outcomes
    }
    reply_correct = 0
    promise_total = 0
    promise_date_correct = 0
    classified_count = 0
    for truth in reply_truth:
        prediction = reply_predictions.get(truth["reply_id"])
        if prediction is not None:
            classified_count += 1
            reply_correct += int(prediction.category.value == truth["true_category"])
        if truth["true_category"] == "promise_to_pay":
            promise_total += 1
            promise_date_correct += int(
                prediction is not None
                and prediction.promised_date is not None
                and prediction.promised_date.isoformat() == truth["true_promised_date"]
            )

    account_count = len(result.customer_outcomes)
    autonomous_accounts = sum(
        outcome.assessment is not None and not outcome.needs_human_review
        for outcome in result.customer_outcomes.values()
    )
    released_rows = _read_csv(data_dir / "released_invoices.csv", ("invoice_id",))
    released_ids = {row["invoice_id"] for row in released_rows}
    # Include released invoices without an open balance in the per-invoice cost denominator.
    invoice_rows = _read_csv(
        data_dir / "invoices.csv",
        ("invoice_id", "customer_id"),
    )
    invoices_evaluated = sum(
        row["customer_id"] in customer_ids and row["invoice_id"] in released_ids
        for row in invoice_rows
    )
    known_costs = [record["cost"] for record in usage_records]
    cost_known = bool(known_costs) and all(cost is not None for cost in known_costs)
    total_cost = (
        sum((Decimal(cost) for cost in known_costs), Decimal(0))
        if cost_known
        else None
    )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of_date": result.as_of_date.isoformat(),
        "split": "test",
        "customers_evaluated": len(customer_ids),
        "metrics": {
            "ageing": {
                "expected_invoices": len(ageing_truth),
                "predicted_invoices": len(predicted_ageing),
                "exact_days_and_bucket_accuracy": _ratio(
                    age_correct, len(ageing_truth)
                ),
                "bucket_accuracy": _ratio(bucket_correct, len(ageing_truth)),
                "amount_within_cent_accuracy": _ratio(
                    amount_correct, len(ageing_truth)
                ),
                "days_overdue_mae": _mae(overdue_errors),
            },
            "customer_dso": {
                "expected_open_accounts": len(dso_truth),
                "predicted_accounts": len(predicted_dso),
                "within_cent_accuracy": _ratio(
                    dso_within_cent, len(dso_truth)
                ),
                "mae_days": _mae(dso_differences),
            },
            "group_dso": {
                "expected_regions": len(group_truth),
                "predicted_regions": len(predicted_groups),
                "within_cent_accuracy": _ratio(
                    group_within_cent, len(group_truth)
                ),
                "mae_days": _mae(group_differences),
            },
            "reply_classification": {
                "expected_replies": len(reply_truth),
                "classified_replies": classified_count,
                "coverage": _ratio(classified_count, len(reply_truth)),
                "accuracy": _ratio(reply_correct, len(reply_truth)),
                "promise_date_accuracy": _ratio(
                    promise_date_correct, promise_total
                ),
            },
            "autonomy": {
                "definition": (
                    "Verified customer assessments that did not escalate, divided "
                    "by customer accounts assessed; owner approval is still required "
                    "before any customer message is sent."
                ),
                "assessed_accounts": account_count,
                "non_escalated_accounts": autonomous_accounts,
                "rate": _ratio(autonomous_accounts, account_count),
            },
            "cost": {
                "invoice_denominator": invoices_evaluated,
                "total_model_cost": str(total_cost) if total_cost is not None else None,
                "cost_per_invoice": (
                    str(total_cost / invoices_evaluated)
                    if total_cost is not None and invoices_evaluated
                    else None
                ),
                "known": cost_known,
            },
        },
    }


def run_test_evaluation(
    data_dir: Path = DATA_DIR,
    as_of_date: date = AS_OF,
) -> dict[str, Any]:
    split_rows = _read_csv(
        data_dir / "evaluation" / "customer_splits.csv",
        ("customer_id", "split"),
    )
    test_customers = {
        row["customer_id"] for row in split_rows if row["split"] == "test"
    }
    if not test_customers:
        raise EvaluationError("The held-out test split has no customers")

    with tempfile.TemporaryDirectory(prefix="collections-eval-") as directory:
        database_path = Path(directory) / "evaluation.db"
        tracker = PaymentTracker(database_path)
        draft_store = DraftStore(database_path)
        runner = CollectionsRunner(
            tracker=tracker,
            draft_store=draft_store,
            data_dir=data_dir,
            prebill_rechecker=lambda _: {
                "decision": "held out from pre-bill evaluation"
            },
        )
        result = runner.run_daily_sweep(
            as_of_date,
            customer_ids=test_customers,
        )
        usage_records = getattr(runner.llm_client, "usage_records", [])
        return build_evaluation_report(
            result,
            data_dir,
            test_customers,
            usage_records,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--as-of-date", type=date.fromisoformat, default=AS_OF)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports") / "collections_evaluation_test.json",
    )
    args = parser.parse_args()
    try:
        report = run_test_evaluation(args.data_dir, args.as_of_date)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except (CollectionsRunnerError, EvaluationError, LLMError, OSError, ValueError) as exc:
        parser.exit(1, f"Evaluation failed: {exc}\n")
    print(f"Evaluation report written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
