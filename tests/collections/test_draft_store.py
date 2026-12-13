"""Tests for persisted drafts and the named-owner approval gate."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from agents.collections.draft_store import (
    DraftAuthorizationError,
    DraftNotFoundError,
    DraftStateError,
    DraftStore,
    DraftStoreError,
)
from agents.collections.schemas import ActionType, DraftMessage, DraftStatus

OWNER = "collections.owner@example.test"


def pending_draft():
    return DraftMessage(
        customer_id="CUST-1",
        invoice_ids=["INV-1"],
        tone="polite and professional",
        subject="Invoice follow-up",
        body="Please let us know when payment is expected.",
        to_email="billguard.test@example.com",
    )


class DraftStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "drafts.db"
        self.store = DraftStore(self.database_path, OWNER)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_saves_and_reloads_pending_draft(self):
        saved = self.store.save_draft(pending_draft())
        reopened = DraftStore(self.database_path, OWNER)
        loaded = reopened.get_draft(saved.draft_id)

        self.assertEqual(loaded.draft, saved.draft)
        self.assertEqual(loaded.draft.status, DraftStatus.PENDING)
        self.assertEqual(len(reopened.list_pending()), 1)

    def test_existing_pending_action_is_reused_for_an_overlapping_invoice(self):
        draft = pending_draft().model_copy(
            update={"action": ActionType.ESCALATION}
        )
        saved = self.store.save_draft(draft)

        found = self.store.find_pending_action(
            "CUST-1",
            ActionType.ESCALATION,
            ("INV-1", "INV-2"),
        )
        missing = self.store.find_pending_action(
            "CUST-1",
            ActionType.FIRM_REMINDER,
            ("INV-1",),
        )

        self.assertEqual(found.draft_id, saved.draft_id)
        self.assertIsNone(missing)

    def test_query_drafts_are_deduplicated_by_source_reply_id(self):
        query_draft = pending_draft().model_copy(
            update={"action": None, "source_id": "REPLY-1"}
        )
        saved = self.store.save_draft(query_draft)

        found = self.store.find_pending_action(
            "CUST-1",
            None,
            ("INV-1",),
            source_id="REPLY-1",
        )
        other_reply = self.store.find_pending_action(
            "CUST-1",
            None,
            ("INV-1",),
            source_id="REPLY-2",
        )

        self.assertEqual(found.draft_id, saved.draft_id)
        self.assertIsNone(other_reply)

    def test_owner_approval_is_persisted_and_audited(self):
        saved = self.store.save_draft(pending_draft())
        approved = self.store.approve(saved.draft_id, OWNER.upper())

        self.assertEqual(approved.draft.status, DraftStatus.APPROVED)
        self.assertEqual(approved.draft.decided_by, OWNER)
        self.assertEqual(
            self.store.get_draft(saved.draft_id).draft.status,
            DraftStatus.APPROVED,
        )
        self.assertEqual(
            [event.action for event in self.store.list_events(saved.draft_id)],
            ["created", "approved"],
        )
        self.assertEqual(self.store.list_pending(), [])

    def test_wrong_owner_cannot_approve_or_reject(self):
        saved = self.store.save_draft(pending_draft())

        with self.assertRaises(DraftAuthorizationError):
            self.store.approve(saved.draft_id, "someone@example.test")
        with self.assertRaises(DraftAuthorizationError):
            self.store.reject(saved.draft_id, " ")
        self.assertEqual(
            self.store.get_draft(saved.draft_id).draft.status,
            DraftStatus.PENDING,
        )

    def test_rejection_is_persisted_and_cannot_be_reversed(self):
        saved = self.store.save_draft(pending_draft())
        rejected = self.store.reject(saved.draft_id, OWNER)

        self.assertEqual(rejected.draft.status, DraftStatus.REJECTED)
        with self.assertRaises(DraftStateError):
            self.store.approve(saved.draft_id, OWNER)

    def test_pending_or_rejected_drafts_cannot_be_retrieved_for_sending(self):
        saved = self.store.save_draft(pending_draft())
        with self.assertRaises(DraftStateError):
            self.store.get_approved_draft_for_sending(saved.draft_id)

        self.store.reject(saved.draft_id, OWNER)
        with self.assertRaises(DraftStateError):
            self.store.get_approved_draft_for_sending(saved.draft_id)

    def test_only_approved_draft_is_available_for_sending(self):
        saved = self.store.save_draft(pending_draft())
        self.store.approve(saved.draft_id, OWNER)

        approved = self.store.get_approved_draft_for_sending(saved.draft_id)
        self.assertEqual(approved.draft.status, DraftStatus.APPROVED)

    def test_delivery_is_recorded_only_after_approval(self):
        saved = self.store.save_draft(pending_draft())
        with self.assertRaises(DraftStateError):
            self.store.mark_sent(saved.draft_id)

        self.store.approve(saved.draft_id, OWNER)
        sent = self.store.mark_sent(saved.draft_id)

        self.assertEqual(sent.draft.status, DraftStatus.SENT)
        self.assertEqual(
            [event.action for event in self.store.list_events(saved.draft_id)],
            ["created", "approved", "sent"],
        )
        with self.assertRaises(DraftStateError):
            self.store.get_approved_draft_for_sending(saved.draft_id)

    def test_unknown_draft_id_is_reported(self):
        with self.assertRaises(DraftNotFoundError):
            self.store.get_draft("unknown")

    def test_decided_draft_cannot_be_saved_as_new(self):
        approved = pending_draft().model_copy(
            update={"status": DraftStatus.APPROVED, "decided_by": OWNER}
        )
        with self.assertRaises(DraftStateError):
            self.store.save_draft(approved)

    def test_corrupt_persisted_draft_raises_store_error(self):
        saved = self.store.save_draft(pending_draft())
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                "UPDATE collections_message_drafts SET draft_json=? WHERE draft_id=?",
                ("{invalid json", saved.draft_id),
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaises(DraftStoreError):
            self.store.get_draft(saved.draft_id)


if __name__ == "__main__":
    unittest.main()
