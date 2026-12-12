"""Tests for deterministic collections action guardrails."""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from agents.collections.payment_tracker import PaymentTracker, PaymentTrackerError
from agents.collections.policy import CollectionsPolicy
from agents.collections.schemas import (
    AccountAssessment,
    ActionType,
    AgeingBucket,
    CheckStatus,
    CustomerState,
)


def assessment(**overrides):
    values = {
        "customer_id": "CUST-1",
        "region": "North",
        "as_of_date": "2026-05-10",
        "invoices": [
            {
                "invoice_id": "INV-1",
                "days_overdue": 31,
                "ageing_bucket": "31-60",
                "amount_outstanding": "100.00",
            }
        ],
        "total_outstanding": "100.00",
        "dso_days": "36.50",
        "risk_score": 50,
        "next_action": "reminder",
        "reason": "The invoice is overdue.",
        "calculation_working": "100 / 1000 * 365 = 36.5",
        "confidence": 0.95,
        "check_status": "verified",
    }
    values.update(overrides)
    return AccountAssessment.model_validate(values)


class FailingTracker:
    def get_state(self, customer_id):
        raise PaymentTrackerError("state store unavailable")


class FailingStepTracker:
    def get_state(self, customer_id):
        return CustomerState(customer_id=customer_id)

    def has_taken_step(self, customer_id, invoice_id, action):
        raise PaymentTrackerError("step store unavailable")


class CollectionsPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.tracker = PaymentTracker(Path(self.temp_dir.name) / "policy.db")
        self.policy = CollectionsPolicy(self.tracker)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_allows_verified_action_when_no_rule_is_violated(self):
        decision = self.policy.evaluate(assessment())

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, ActionType.REMINDER)
        self.assertEqual(decision.reason, "")

    def test_60_day_invoice_is_escalated_even_if_model_suggests_no_action(self):
        item = assessment().invoices[0].model_copy(
            update={"days_overdue": 60, "ageing_bucket": AgeingBucket.DAYS_31_60}
        )
        candidate = assessment(
            invoices=[item],
            next_action=ActionType.NO_ACTION,
        )

        decision = self.policy.evaluate(candidate)

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, ActionType.ESCALATION)
        self.assertIn("at least 60 days", decision.reason)

    def test_60_day_escalation_is_not_repeated(self):
        item = assessment().invoices[0].model_copy(
            update={"days_overdue": 60, "ageing_bucket": AgeingBucket.DAYS_31_60}
        )
        self.tracker.record_completed_action(
            "CUST-1", "INV-1", ActionType.ESCALATION, date(2026, 5, 1)
        )

        decision = self.policy.evaluate(
            assessment(invoices=[item], next_action=ActionType.REMINDER)
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("escalation was already taken", decision.reason)

    def test_open_dispute_still_pauses_required_60_day_escalation(self):
        item = assessment().invoices[0].model_copy(
            update={"days_overdue": 60, "ageing_bucket": AgeingBucket.DAYS_31_60}
        )
        self.tracker.record_dispute("CUST-1", "INV-1")

        decision = self.policy.evaluate(
            assessment(invoices=[item], next_action=ActionType.NO_ACTION)
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)

    def test_59_days_does_not_force_escalation(self):
        item = assessment().invoices[0].model_copy(
            update={"days_overdue": 59, "ageing_bucket": AgeingBucket.DAYS_31_60}
        )
        candidate = assessment(invoices=[item], next_action=ActionType.NO_ACTION)

        decision = self.policy.evaluate(candidate)

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, ActionType.NO_ACTION)

    def test_collection_message_before_due_date_requires_review(self):
        item = assessment().invoices[0].model_copy(
            update={"days_overdue": 0, "ageing_bucket": AgeingBucket.CURRENT}
        )

        decision = self.policy.evaluate(assessment(invoices=[item]))

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("before an invoice is overdue", decision.reason)

    def test_open_dispute_pauses_reminder_actions(self):
        self.tracker.record_dispute("CUST-1", "INV-1")

        decision = self.policy.evaluate(assessment())

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("dispute is open", decision.reason)

    def test_open_dispute_pauses_collection_call_tasks(self):
        self.tracker.record_dispute("CUST-1", "INV-1")

        decision = self.policy.evaluate(
            assessment(next_action=ActionType.CALL_TASK)
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("call tasks are paused", decision.reason)

    def test_repeated_action_requires_review(self):
        self.tracker.record_completed_action(
            "CUST-1", "INV-1", ActionType.REMINDER, date(2026, 4, 20)
        )

        decision = self.policy.evaluate(assessment())

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("already taken", decision.reason)
        self.assertEqual(decision.invoice_id, "INV-1")

    def test_a_later_step_is_not_blocked_by_an_earlier_step(self):
        self.tracker.record_completed_action(
            "CUST-1", "INV-1", ActionType.REMINDER, date(2026, 4, 20)
        )

        decision = self.policy.evaluate(
            assessment(next_action=ActionType.FIRM_REMINDER)
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, ActionType.FIRM_REMINDER)

    def test_unverified_assessment_requires_review_without_reading_state(self):
        candidate = assessment(check_status=CheckStatus.FAILED)
        decision = CollectionsPolicy(FailingTracker()).evaluate(candidate)

        self.assertFalse(decision.allowed)
        self.assertIn("independent check", decision.reason)

    def test_tracker_failure_fails_closed_to_human_review(self):
        decision = CollectionsPolicy(FailingTracker()).evaluate(assessment())

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("could not be read", decision.reason)

    def test_tracker_step_lookup_failure_fails_closed(self):
        decision = CollectionsPolicy(FailingStepTracker()).evaluate(assessment())

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, ActionType.HUMAN_REVIEW)
        self.assertIn("could not be checked", decision.reason)

    def test_inconsistent_dispute_snapshot_requires_review(self):
        self.tracker.save_state(
            CustomerState(customer_id="CUST-1", dispute_open=True)
        )

        decision = self.policy.evaluate(assessment())

        self.assertFalse(decision.allowed)
        self.assertIn("inconsistent", decision.reason)


if __name__ == "__main__":
    unittest.main()
