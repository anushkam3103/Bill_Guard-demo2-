"""Tests for persistent, idempotent customer collection state."""

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from agents.collections.payment_tracker import (
    ActivePromiseConflictError,
    PaymentTracker,
    PaymentTrackerError,
)
from agents.collections.schemas import ActionType, CustomerState


class PaymentTrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "collections.db"
        self.tracker = PaymentTracker(self.database_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_new_customer_gets_empty_state(self):
        state = self.tracker.get_state("CUST-1")

        self.assertEqual(state.customer_id, "CUST-1")
        self.assertEqual(state.steps_taken, [])
        self.assertFalse(state.dispute_open)

    def test_state_persists_between_tracker_instances(self):
        self.tracker.record_completed_action(
            "CUST-1",
            "INV-1",
            ActionType.REMINDER,
            date(2026, 12, 1),
        )

        reopened = PaymentTracker(self.database_path)
        state = reopened.get_state("CUST-1")

        self.assertEqual(state.steps_taken, ["INV-1:reminder"])
        self.assertEqual(state.last_action, ActionType.REMINDER)
        self.assertEqual(state.last_action_date, date(2026, 12, 1))

    def test_completed_action_is_recorded_once(self):
        first_result = self.tracker.record_completed_action(
            "CUST-1", "INV-1", ActionType.REMINDER, date(2026, 12, 1)
        )
        second_result = self.tracker.record_completed_action(
            "CUST-1", "INV-1", ActionType.REMINDER, date(2026, 12, 2)
        )

        self.assertTrue(first_result)
        self.assertFalse(second_result)
        self.assertTrue(
            self.tracker.has_taken_step("CUST-1", "INV-1", ActionType.REMINDER)
        )
        self.assertEqual(
            self.tracker.get_state("CUST-1").last_action_date,
            date(2026, 12, 1),
        )

    def test_processed_reply_is_recorded_once(self):
        first_result = self.tracker.record_processed_reply("CUST-1", "REPLY-1")
        second_result = self.tracker.record_processed_reply("CUST-1", "REPLY-1")

        self.assertTrue(first_result)
        self.assertFalse(second_result)
        self.assertTrue(self.tracker.has_processed_reply("CUST-1", "REPLY-1"))

    def test_distinct_invoice_actions_are_tracked_separately(self):
        self.tracker.record_completed_action(
            "CUST-1", "INV-1", ActionType.REMINDER, date(2026, 12, 1)
        )

        self.assertFalse(
            self.tracker.has_taken_step("CUST-1", "INV-2", ActionType.REMINDER)
        )
        self.assertFalse(
            self.tracker.has_taken_step("CUST-1", "INV-1", ActionType.FIRM_REMINDER)
        )

    def test_non_actions_cannot_be_recorded_as_completed(self):
        for action in (ActionType.NO_ACTION, ActionType.HUMAN_REVIEW):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.tracker.record_completed_action(
                    "CUST-1", "INV-1", action, date(2026, 12, 1)
                )

    def test_promise_and_dispute_state_persist(self):
        self.tracker.record_promise(
            "CUST-1", "INV-1", date(2026, 12, 15)
        )
        self.tracker.record_dispute("CUST-1", "INV-2")

        state = PaymentTracker(self.database_path).get_state("CUST-1")
        self.assertEqual(state.promise_invoice_id, "INV-1")
        self.assertEqual(state.promise_date, date(2026, 12, 15))
        self.assertTrue(state.dispute_open)
        self.assertEqual(state.disputed_invoice_ids, ["INV-2"])

    def test_duplicate_promise_and_dispute_are_idempotent(self):
        self.assertTrue(
            self.tracker.record_promise(
                "CUST-1", "INV-1", date(2026, 12, 15)
            )
        )
        self.assertFalse(
            self.tracker.record_promise(
                "CUST-1", "INV-1", date(2026, 12, 15)
            )
        )
        self.assertTrue(self.tracker.record_dispute("CUST-1", "INV-2"))
        self.assertFalse(self.tracker.record_dispute("CUST-1", "INV-2"))

    def test_promise_for_another_invoice_does_not_replace_active_promise(self):
        self.tracker.record_promise("CUST-1", "INV-1", date(2026, 12, 15))

        with self.assertRaises(ActivePromiseConflictError):
            self.tracker.record_promise("CUST-1", "INV-2", date(2026, 12, 20))

        state = self.tracker.get_state("CUST-1")
        self.assertEqual(state.promise_invoice_id, "INV-1")
        self.assertEqual(state.promise_date, date(2026, 12, 15))

    def test_updated_promise_date_for_same_invoice_is_saved(self):
        self.tracker.record_promise("CUST-1", "INV-1", date(2026, 12, 15))

        self.assertTrue(
            self.tracker.record_promise("CUST-1", "INV-1", date(2026, 12, 20))
        )
        self.assertEqual(
            self.tracker.get_state("CUST-1").promise_date,
            date(2026, 12, 20),
        )

    def test_incomplete_persisted_promise_state_is_rejected(self):
        self.tracker.save_state(
            CustomerState(customer_id="CUST-1", promise_invoice_id="INV-1")
        )

        with self.assertRaises(PaymentTrackerError):
            self.tracker.record_promise("CUST-1", "INV-2", date(2026, 12, 20))

    def test_clear_promise_only_clears_the_matching_invoice(self):
        self.tracker.record_promise(
            "CUST-1", "INV-1", date(2026, 12, 15)
        )

        self.assertFalse(self.tracker.clear_promise("CUST-1", "INV-2"))
        self.assertTrue(self.tracker.clear_promise("CUST-1", "INV-1"))
        self.assertFalse(self.tracker.clear_promise("CUST-1", "INV-1"))
        state = self.tracker.get_state("CUST-1")
        self.assertIsNone(state.promise_date)
        self.assertEqual(state.promise_invoice_id, "")

    def test_resolving_one_dispute_keeps_other_disputes_open(self):
        self.tracker.record_dispute("CUST-1", "INV-1")
        self.tracker.record_dispute("CUST-1", "INV-2")

        self.assertTrue(self.tracker.resolve_dispute("CUST-1", "INV-1"))
        state = self.tracker.get_state("CUST-1")
        self.assertTrue(state.dispute_open)
        self.assertEqual(state.disputed_invoice_ids, ["INV-2"])
        self.assertFalse(self.tracker.resolve_dispute("CUST-1", "INV-1"))

        self.assertTrue(self.tracker.resolve_dispute("CUST-1", "INV-2"))
        self.assertFalse(self.tracker.get_state("CUST-1").dispute_open)

    def test_invalid_stored_state_raises_explicit_error(self):
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                """INSERT INTO collections_customer_state(customer_id,state_json,updated_at)
                VALUES(?,?,?)""",
                ("CUST-1", "{invalid json", "2026-12-01T00:00:00+00:00"),
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaises(PaymentTrackerError):
            self.tracker.get_state("CUST-1")

    def test_empty_customer_id_is_rejected(self):
        with self.assertRaises(ValueError):
            self.tracker.get_state(" ")


if __name__ == "__main__":
    unittest.main()
