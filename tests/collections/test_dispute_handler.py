"""Tests for reply routing and its customer-state changes."""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from agents.collections.dispute_handler import (
    CustomerReplyHandler,
    ReplyHandlingAction,
)
from agents.collections.payment_tracker import PaymentTracker, PaymentTrackerError
from agents.collections.schemas import ReplyClassification


def classification(category, **overrides):
    values = {
        "reply_id": "REPLY-1",
        "customer_id": "CUST-1",
        "invoice_id": "INV-1",
        "category": category,
        "promised_date": None,
        "summary": "Customer replied.",
        "confidence": 0.95,
    }
    values.update(overrides)
    return ReplyClassification(**values)


class FailingTracker:
    def record_dispute(self, customer_id, invoice_id):
        raise PaymentTrackerError("state store unavailable")


class CustomerReplyHandlerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.tracker = PaymentTracker(Path(self.temp_dir.name) / "collections.db")
        self.handler = CustomerReplyHandler(self.tracker)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_dispute_is_recorded_and_routed_to_prebill(self):
        outcome = self.handler.handle(classification("dispute"))

        self.assertEqual(outcome.action, ReplyHandlingAction.PREBILL_RECHECK)
        self.assertTrue(outcome.state_changed)
        state = self.tracker.get_state("CUST-1")
        self.assertTrue(state.dispute_open)
        self.assertEqual(state.disputed_invoice_ids, ["INV-1"])

    def test_duplicate_dispute_does_not_repeat_state_change(self):
        self.handler.handle(classification("dispute"))
        outcome = self.handler.handle(classification("dispute"))

        self.assertEqual(outcome.action, ReplyHandlingAction.PREBILL_RECHECK)
        self.assertFalse(outcome.state_changed)

    def test_dispute_without_invoice_requires_review(self):
        outcome = self.handler.handle(classification("dispute", invoice_id=""))

        self.assertEqual(outcome.action, ReplyHandlingAction.HUMAN_REVIEW)
        self.assertFalse(self.tracker.get_state("CUST-1").dispute_open)

    def test_promise_is_recorded_and_follow_up_waits_for_date(self):
        outcome = self.handler.handle(
            classification(
                "promise_to_pay",
                promised_date=date(2026, 12, 15),
            )
        )

        self.assertEqual(outcome.action, ReplyHandlingAction.WAIT_FOR_PROMISE)
        self.assertTrue(outcome.state_changed)
        self.assertEqual(outcome.promised_date, date(2026, 12, 15))
        state = self.tracker.get_state("CUST-1")
        self.assertEqual(state.promise_invoice_id, "INV-1")
        self.assertEqual(state.promise_date, date(2026, 12, 15))

    def test_already_paid_is_verified_but_not_marked_paid(self):
        outcome = self.handler.handle(classification("already_paid"))

        self.assertEqual(outcome.action, ReplyHandlingAction.VERIFY_PAYMENT)
        self.assertEqual(self.tracker.get_state("CUST-1").steps_taken, [])

    def test_query_is_routed_to_draft_only_response(self):
        outcome = self.handler.handle(classification("query"))

        self.assertEqual(outcome.action, ReplyHandlingAction.DRAFT_QUERY_RESPONSE)
        self.assertIn("do not send", outcome.reason)

    def test_low_confidence_reply_is_not_applied_to_state(self):
        outcome = self.handler.handle(classification("dispute", confidence=0.5))

        self.assertEqual(outcome.action, ReplyHandlingAction.HUMAN_REVIEW)
        self.assertFalse(self.tracker.get_state("CUST-1").dispute_open)

    def test_missing_customer_identity_requires_review(self):
        outcome = self.handler.handle(
            classification("query", customer_id=" ")
        )

        self.assertEqual(outcome.action, ReplyHandlingAction.HUMAN_REVIEW)

    def test_state_store_failure_escalates(self):
        handler = CustomerReplyHandler(FailingTracker())
        outcome = handler.handle(classification("dispute"))

        self.assertEqual(outcome.action, ReplyHandlingAction.HUMAN_REVIEW)

    def test_confirmed_missed_promise_clears_state_and_requests_reassessment(self):
        self.tracker.record_promise(
            "CUST-1", "INV-1", date(2026, 12, 15)
        )
        outcome = self.handler.handle_confirmed_missed_promise("CUST-1", "INV-1")

        self.assertEqual(outcome.action, ReplyHandlingAction.REASSESS_ACCOUNT)
        self.assertTrue(outcome.state_changed)
        state = self.tracker.get_state("CUST-1")
        self.assertIsNone(state.promise_date)
        self.assertEqual(state.promise_invoice_id, "")

    def test_duplicate_missed_promise_event_does_not_repeat_action(self):
        self.tracker.record_promise(
            "CUST-1", "INV-1", date(2026, 12, 15)
        )
        self.handler.handle_confirmed_missed_promise("CUST-1", "INV-1")
        outcome = self.handler.handle_confirmed_missed_promise("CUST-1", "INV-1")

        self.assertEqual(outcome.action, ReplyHandlingAction.NO_ACTION)
        self.assertFalse(outcome.state_changed)

    def test_missed_promise_for_different_invoice_requires_review(self):
        self.tracker.record_promise(
            "CUST-1", "INV-1", date(2026, 12, 15)
        )
        outcome = self.handler.handle_confirmed_missed_promise("CUST-1", "INV-2")

        self.assertEqual(outcome.action, ReplyHandlingAction.HUMAN_REVIEW)


if __name__ == "__main__":
    unittest.main()
