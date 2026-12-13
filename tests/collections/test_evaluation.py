"""Tests for held-out collections scorecard calculations."""

import csv
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from agents.collections.schemas import (
    AccountAssessment,
    CheckStatus,
    GroupDSO,
    ReplyClassification,
)
from scripts.evaluate_collections import build_evaluation_report


def write_rows(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


class CollectionsEvaluationTests(unittest.TestCase):
    def test_report_scores_held_out_predictions_and_cost(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            evaluation_dir = data_dir / "evaluation"
            evaluation_dir.mkdir()
            write_rows(
                evaluation_dir / "ground_truth_ageing.csv",
                ["invoice_id", "customer_id", "amount_outstanding", "days_overdue", "ageing_bucket"],
                [{
                    "invoice_id": "INV-1",
                    "customer_id": "CUST-1",
                    "amount_outstanding": "80.00",
                    "days_overdue": "25",
                    "ageing_bucket": "1-30",
                }],
            )
            write_rows(
                evaluation_dir / "ground_truth_dso.csv",
                ["customer_id", "total_outstanding", "dso_days"],
                [{
                    "customer_id": "CUST-1",
                    "total_outstanding": "80.00",
                    "dso_days": "292.00",
                }],
            )
            write_rows(
                evaluation_dir / "ground_truth_dso_group.csv",
                ["region", "split", "total_outstanding", "dso_days"],
                [{
                    "region": "North",
                    "split": "test",
                    "total_outstanding": "80.00",
                    "dso_days": "292.00",
                }],
            )
            write_rows(
                data_dir / "customer_replies.csv",
                ["reply_id", "customer_id", "true_category", "true_promised_date", "split"],
                [{
                    "reply_id": "REPLY-1",
                    "customer_id": "CUST-1",
                    "true_category": "query",
                    "true_promised_date": "",
                    "split": "test",
                }],
            )
            write_rows(
                data_dir / "released_invoices.csv",
                ["invoice_id"],
                [{"invoice_id": "INV-1"}],
            )
            write_rows(
                data_dir / "invoices.csv",
                ["invoice_id", "customer_id"],
                [{"invoice_id": "INV-1", "customer_id": "CUST-1"}],
            )

            assessment = AccountAssessment(
                customer_id="CUST-1",
                region="North",
                as_of_date=date(2026, 5, 10),
                invoices=[{
                    "invoice_id": "INV-1",
                    "days_overdue": 25,
                    "ageing_bucket": "1-30",
                    "amount_outstanding": Decimal("80.00"),
                }],
                total_outstanding=Decimal("80.00"),
                dso_days=Decimal("292.00"),
                risk_score=40,
                next_action="no_action",
                reason="No further action.",
                calculation_working="80 / 100 * 365 = 292",
                confidence=0.95,
                check_status=CheckStatus.VERIFIED,
            )
            group = GroupDSO(
                region="North",
                as_of_date=date(2026, 5, 10),
                total_outstanding=Decimal("80.00"),
                credit_sales_365d=Decimal("100.00"),
                dso_days=Decimal("292.00"),
                calculation_working="80 / 100 * 365 = 292",
                confidence=0.95,
                check_status=CheckStatus.VERIFIED,
            )
            reply = ReplyClassification(
                reply_id="REPLY-1",
                customer_id="CUST-1",
                invoice_id="INV-1",
                category="query",
                promised_date=None,
                summary="Customer asked a question.",
                confidence=0.95,
            )
            result = SimpleNamespace(
                as_of_date=date(2026, 5, 10),
                customer_outcomes={
                    "CUST-1": SimpleNamespace(
                        assessment=assessment,
                        needs_human_review=False,
                    )
                },
                group_outcomes={
                    "North": SimpleNamespace(assessment=group)
                },
                reply_outcomes=[
                    SimpleNamespace(reply_id="REPLY-1", classification=reply)
                ],
            )

            report = build_evaluation_report(
                result,
                data_dir,
                {"CUST-1"},
                [{"cost": Decimal("0.12")}],
            )

        self.assertEqual(
            report["metrics"]["ageing"]["exact_days_and_bucket_accuracy"],
            1.0,
        )
        self.assertEqual(report["metrics"]["customer_dso"]["within_cent_accuracy"], 1.0)
        self.assertEqual(report["metrics"]["group_dso"]["within_cent_accuracy"], 1.0)
        self.assertEqual(
            report["metrics"]["reply_classification"]["accuracy"],
            1.0,
        )
        self.assertEqual(report["metrics"]["autonomy"]["rate"], 1.0)
        self.assertEqual(report["metrics"]["cost"]["cost_per_invoice"], "0.12")


if __name__ == "__main__":
    unittest.main()
