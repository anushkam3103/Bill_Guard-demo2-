"""Tests for loading collections source data and running a safe sweep."""

import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from agents.collections.collections_runner import (
    CollectionsRunner,
    CollectionsRunnerError,
)
from agents.collections.dispute_handler import ReplyHandlingAction
from agents.collections.llm_client import FakeLLMClient
from agents.collections.payment_tracker import PaymentTracker
from agents.collections.schemas import ActionType, CheckStatus, DraftStatus
from app.config import APPROVAL_OWNER_EMAIL


def write_rows(directory: Path, filename: str, columns: list[str], rows):
    with (directory / filename).open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def valid_customer_assessment():
    return {
        "customer_id": "CUST-1",
        "region": "North",
        "as_of_date": "2026-05-10",
        "invoices": [
            {
                "invoice_id": "INV-1",
                "days_overdue": 25,
                "ageing_bucket": "1-30",
                "amount_outstanding": "80.00",
            }
        ],
        "total_outstanding": "80.00",
        "dso_days": "292.00",
        "risk_score": 40,
        "next_action": "reminder",
        "reason": "An invoice is overdue.",
        "calculation_working": "80 / 100 * 365 = 292",
        "confidence": 0.95,
    }


def valid_group_dso():
    return {
        "region": "North",
        "as_of_date": "2026-05-10",
        "total_outstanding": "80.00",
        "credit_sales_365d": "100.00",
        "dso_days": "292.00",
        "calculation_working": "80 / 100 * 365 = 292",
        "confidence": 0.95,
    }

def valid_generated_message():
    return {
        "customer_id": "CUST-1",
        "invoice_ids": ["INV-1"],
        "to_email": "billguard.test@example.com",
        "tone": "polite",
        "subject": "Invoice INV-1",
        "body": "Please review the outstanding invoice.",
        "confidence": 0.95,
    }


class CollectionsRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name)
        write_rows(
            self.data_dir,
            "customers.csv",
            ["customer_id", "region", "historical_avg_days_to_pay"],
            [{"customer_id": "CUST-1", "region": "North", "historical_avg_days_to_pay": "30"}],
        )
        write_rows(
            self.data_dir,
            "invoices.csv",
            ["invoice_id", "customer_id", "invoice_date", "due_date", "total_amount"],
            [{
                "invoice_id": "INV-1",
                "customer_id": "CUST-1",
                "invoice_date": "2026-04-01",
                "due_date": "2026-04-15",
                "total_amount": "100.00",
            }],
        )
        write_rows(
            self.data_dir,
            "released_invoices.csv",
            ["invoice_id"],
            [{"invoice_id": "INV-1"}],
        )
        write_rows(
            self.data_dir,
            "payments.csv",
            ["payment_id", "invoice_id", "customer_id", "payment_date", "amount_paid"],
            [{
                "payment_id": "PAY-1",
                "invoice_id": "INV-1",
                "customer_id": "CUST-1",
                "payment_date": "2026-05-01",
                "amount_paid": "20.00",
            }],
        )
        write_rows(
            self.data_dir,
            "collection_history.csv",
            ["history_id", "customer_id", "invoice_id", "action_type", "action_date"],
            [{
                "history_id": "HIS-1",
                "customer_id": "CUST-1",
                "invoice_id": "INV-1",
                "action_type": "reminder",
                "action_date": "2026-04-20",
            }],
        )
        write_rows(
            self.data_dir,
            "customer_replies.csv",
            ["reply_id", "customer_id", "invoice_id", "received_date", "subject", "body"],
            [],
        )
        write_rows(
            self.data_dir,
            "customer_contacts.csv",
            ["customer_id", "contact_name", "email"],
            [{
                "customer_id": "CUST-1",
                "contact_name": "AP team",
                "email": "billguard.test@example.com",
            }],
        )
        self.tracker = PaymentTracker(self.data_dir / "collections.db")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_run_builds_assessments_and_seeds_history_once(self):
        runner = CollectionsRunner(
            llm_client=FakeLLMClient(
                [valid_customer_assessment(), valid_group_dso()]
            ),
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        result = runner.run_daily_sweep(date(2026, 5, 10))

        self.assertEqual(
            result.customer_outcomes["CUST-1"].assessment.check_status,
            CheckStatus.VERIFIED,
        )
        self.assertEqual(
            result.customer_outcomes["CUST-1"].assessment.next_action,
            ActionType.HUMAN_REVIEW,
        )
        self.assertIn(
            "already taken",
            result.customer_outcomes["CUST-1"].escalation.reason,
        )
        self.assertEqual(
            result.customer_outcomes["CUST-1"].escalation.invoice_id,
            "INV-1",
        )
        self.assertEqual(
            result.group_outcomes["North"].assessment.check_status,
            CheckStatus.VERIFIED,
        )
        self.assertTrue(
            self.tracker.has_taken_step("CUST-1", "INV-1", ActionType.REMINDER)
        )
        self.assertEqual(
            result.customer_contacts["CUST-1"].email,
            "billguard.test@example.com",
        )

    def test_missing_released_invoice_manifest_fails_closed(self):
        (self.data_dir / "released_invoices.csv").unlink()
        runner = CollectionsRunner(
            llm_client=FakeLLMClient([]),
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        with self.assertRaisesRegex(CollectionsRunnerError, "released_invoices.csv"):
            runner.run_daily_sweep(date(2026, 5, 10))

    def test_reply_evaluation_labels_are_not_sent_to_the_classifier(self):
        write_rows(
            self.data_dir,
            "customer_replies.csv",
            [
                "reply_id",
                "customer_id",
                "invoice_id",
                "received_date",
                "subject",
                "body",
                "true_category",
                "true_promised_date",
                "split",
            ],
            [{
                "reply_id": "REPLY-1",
                "customer_id": "CUST-1",
                "invoice_id": "INV-1",
                "received_date": "2026-05-05",
                "subject": "Invoice copy",
                "body": "Please resend the invoice.",
                "true_category": "query",
                "true_promised_date": "",
                "split": "test",
            }],
        )
        client = FakeLLMClient(
            [
                {
                    "reply_id": "REPLY-1",
                    "customer_id": "CUST-1",
                    "invoice_id": "INV-1",
                    "category": "query",
                    "promised_date": None,
                    "summary": "Customer asks for a copy.",
                    "confidence": 0.95,
                },
                valid_generated_message(),
                valid_customer_assessment(),
                valid_group_dso(),
            ]
        )
        runner = CollectionsRunner(
            llm_client=client,
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        result = runner.run_daily_sweep(date(2026, 5, 10))

        self.assertEqual(
            result.reply_outcomes[0].action,
            ReplyHandlingAction.DRAFT_QUERY_RESPONSE,
        )
        self.assertIsNotNone(result.reply_outcomes[0].draft_id)
        reply_prompt = client.calls[0][1]
        self.assertNotIn("true_category", reply_prompt)
        self.assertNotIn("true_promised_date", reply_prompt)
        self.assertNotIn('"split"', reply_prompt)

    def test_sweep_escalates_at_60_days_and_saves_pending_draft(self):
        response = valid_customer_assessment()
        response["as_of_date"] = "2026-06-14"
        response["invoices"][0]["days_overdue"] = 60
        response["invoices"][0]["ageing_bucket"] = "31-60"
        response["next_action"] = "no_action"
        group_response = valid_group_dso()
        group_response["as_of_date"] = "2026-06-14"
        client = FakeLLMClient(
            [response, valid_generated_message(), group_response]
        )
        runner = CollectionsRunner(
            llm_client=client,
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        result = runner.run_daily_sweep(date(2026, 6, 14))

        outcome = result.customer_outcomes["CUST-1"]
        self.assertEqual(outcome.assessment.next_action, ActionType.ESCALATION)
        self.assertEqual(result.ranked_customer_ids, ("CUST-1",))
        self.assertEqual(len(result.draft_outcomes), 1)
        self.assertIsNotNone(result.draft_outcomes[0].draft_id)
        pending = runner.draft_store.list_pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].draft.status, DraftStatus.PENDING)
        self.assertEqual(pending[0].draft.action, ActionType.ESCALATION)
        runner.draft_store.approve(
            result.draft_outcomes[0].draft_id,
            APPROVAL_OWNER_EMAIL,
        )
        self.assertEqual(
            runner.record_message_delivery(
                result.draft_outcomes[0].draft_id,
                date(2026, 6, 14),
            ),
            1,
        )
        self.assertTrue(
            self.tracker.has_taken_step(
                "CUST-1", "INV-1", ActionType.ESCALATION
            )
        )
        self.assertEqual(
            runner.draft_store.get_draft(result.draft_outcomes[0].draft_id).draft.status,
            DraftStatus.SENT,
        )
        self.assertEqual(
            runner.record_message_delivery(
                result.draft_outcomes[0].draft_id,
                date(2026, 6, 14),
            ),
            0,
        )

    def test_expired_promise_is_cleared_for_sweep_reassessment(self):
        self.tracker.record_promise(
            "CUST-1", "INV-1", date(2026, 5, 1)
        )
        runner = CollectionsRunner(
            llm_client=FakeLLMClient(
                [valid_customer_assessment(), valid_group_dso()]
            ),
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        result = runner.run_daily_sweep(date(2026, 5, 10))

        self.assertEqual(len(result.promise_outcomes), 1)
        self.assertEqual(
            result.promise_outcomes[0].action,
            ReplyHandlingAction.REASSESS_ACCOUNT,
        )
        state = self.tracker.get_state("CUST-1")
        self.assertIsNone(state.promise_date)
        self.assertEqual(state.promise_invoice_id, "")

    def test_already_paid_reply_is_checked_against_payment_records(self):
        write_rows(
            self.data_dir,
            "payments.csv",
            ["payment_id", "invoice_id", "customer_id", "payment_date", "amount_paid"],
            [
                {
                    "payment_id": "PAY-1",
                    "invoice_id": "INV-1",
                    "customer_id": "CUST-1",
                    "payment_date": "2026-05-01",
                    "amount_paid": "100.00",
                }
            ],
        )
        write_rows(
            self.data_dir,
            "customer_replies.csv",
            ["reply_id", "customer_id", "invoice_id", "received_date", "subject", "body"],
            [{
                "reply_id": "REPLY-P",
                "customer_id": "CUST-1",
                "invoice_id": "INV-1",
                "received_date": "2026-05-05",
                "subject": "Payment sent",
                "body": "We already paid the invoice.",
            }],
        )
        group_response = valid_group_dso()
        group_response["total_outstanding"] = "0.00"
        group_response["dso_days"] = "0.00"
        client = FakeLLMClient(
            [
                {
                    "reply_id": "REPLY-P",
                    "customer_id": "CUST-1",
                    "invoice_id": "INV-1",
                    "category": "already_paid",
                    "promised_date": None,
                    "summary": "Customer says it was paid.",
                    "confidence": 0.95,
                },
                group_response,
            ]
        )
        runner = CollectionsRunner(
            llm_client=client,
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        result = runner.run_daily_sweep(date(2026, 5, 10))

        self.assertEqual(
            result.reply_outcomes[0].action,
            ReplyHandlingAction.PAYMENT_VERIFIED,
        )

    def test_processed_query_reply_is_not_classified_again(self):
        reply_rows = [{
            "reply_id": "REPLY-1",
            "customer_id": "CUST-1",
            "invoice_id": "INV-1",
            "received_date": "2026-05-05",
            "subject": "Invoice copy",
            "body": "Please resend the invoice.",
        }]
        first_client = FakeLLMClient(
            [
                {
                    "reply_id": "REPLY-1",
                    "customer_id": "CUST-1",
                    "invoice_id": "INV-1",
                    "category": "query",
                    "promised_date": None,
                    "summary": "Customer asks for a copy.",
                    "confidence": 0.95,
                },
                valid_generated_message(),
                valid_customer_assessment(),
                valid_group_dso(),
            ]
        )
        runner = CollectionsRunner(
            llm_client=first_client,
            tracker=self.tracker,
            data_dir=self.data_dir,
        )
        write_rows(
            self.data_dir,
            "customer_replies.csv",
            ["reply_id", "customer_id", "invoice_id", "received_date", "subject", "body"],
            reply_rows,
        )
        runner.run_daily_sweep(date(2026, 5, 10))

        second_client = FakeLLMClient(
            [valid_customer_assessment(), valid_group_dso()]
        )
        second_runner = CollectionsRunner(
            llm_client=second_client,
            tracker=self.tracker,
            data_dir=self.data_dir,
        )

        result = second_runner.run_daily_sweep(date(2026, 5, 10))

        self.assertEqual(result.reply_outcomes[0].action, ReplyHandlingAction.NO_ACTION)
        self.assertEqual(len(second_client.calls), 2)

    def test_dispute_reply_invokes_prebill_recheck(self):
        write_rows(
            self.data_dir,
            "customer_replies.csv",
            ["reply_id", "customer_id", "invoice_id", "received_date", "subject", "body"],
            [{
                "reply_id": "REPLY-D",
                "customer_id": "CUST-1",
                "invoice_id": "INV-1",
                "received_date": "2026-05-05",
                "subject": "Dispute",
                "body": "We dispute the invoice.",
            }],
        )
        checks = []
        client = FakeLLMClient(
            [
                {
                    "reply_id": "REPLY-D",
                    "customer_id": "CUST-1",
                    "invoice_id": "INV-1",
                    "category": "dispute",
                    "promised_date": None,
                    "summary": "Customer disputes the invoice.",
                    "confidence": 0.95,
                },
                valid_customer_assessment(),
                valid_group_dso(),
            ]
        )
        runner = CollectionsRunner(
            llm_client=client,
            tracker=self.tracker,
            data_dir=self.data_dir,
            prebill_rechecker=lambda invoice_id: (
                checks.append(invoice_id) or {"decision": "flag"}
            ),
        )

        result = runner.run_daily_sweep(date(2026, 5, 10))

        self.assertEqual(checks, ["INV-1"])
        self.assertEqual(
            result.reply_outcomes[0].action,
            ReplyHandlingAction.PREBILL_RECHECK,
        )
        self.assertIn("flag", result.reply_outcomes[0].reason)


if __name__ == "__main__":
    unittest.main()
