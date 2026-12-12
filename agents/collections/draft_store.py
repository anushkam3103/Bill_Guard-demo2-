"""Persist message drafts and enforce the named-owner approval gate."""

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from pydantic import ValidationError

from agents.collections.schemas import ActionType, DraftMessage, DraftStatus
from app.config import APPROVAL_OWNER_EMAIL, DATABASE_PATH


class DraftStoreError(Exception):
    """The draft store could not safely read, write, or transition a draft."""


class DraftNotFoundError(DraftStoreError):
    """No saved draft exists for the requested ID."""


class DraftAuthorizationError(DraftStoreError):
    """The decision was not made by the configured approval owner."""


class DraftStateError(DraftStoreError):
    """The requested draft state transition is not allowed."""


@dataclass(frozen=True)
class StoredDraft:
    """A message draft with its stable ID and persistence timestamps."""

    draft_id: str
    draft: DraftMessage
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class DraftEvent:
    """An audit record for draft creation or owner decision."""

    action: str
    actor: str
    created_at: str


class DraftStore:
    """Save pending drafts and allow only the named owner to approve or reject."""

    def __init__(
        self,
        path: Path | str | None = None,
        owner_email: str | None = None,
    ) -> None:
        self.path = Path(path or DATABASE_PATH)
        if not self.path.is_absolute():
            self.path = Path.cwd() / self.path
        self.owner_email = (owner_email or APPROVAL_OWNER_EMAIL).strip()
        if not self.owner_email:
            raise ValueError("An approval owner email must be configured")
        self.initialize()

    def initialize(self) -> None:
        """Create draft and audit tables in the configured SQLite database."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DraftStoreError("Could not prepare the draft store") from exc

        with self._connection(write=True) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS collections_message_drafts (
                    draft_id TEXT PRIMARY KEY,
                    draft_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS collections_message_draft_events (
                    event_id TEXT PRIMARY KEY,
                    draft_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(draft_id)
                        REFERENCES collections_message_drafts(draft_id)
                )"""
            )

    def save_draft(self, draft: DraftMessage) -> StoredDraft:
        """Persist a new pending draft; already-decided drafts cannot be inserted."""
        if draft.status != DraftStatus.PENDING or draft.decided_by.strip():
            raise DraftStateError("Only undecided pending drafts can be saved")
        validated_draft = self._validate_draft(draft.model_dump())
        draft_id = str(uuid4())
        now = self._now()
        with self._connection(write=True) as connection:
            connection.execute(
                """INSERT INTO collections_message_drafts(
                    draft_id,draft_json,status,created_at,updated_at
                ) VALUES(?,?,?,?,?)""",
                (
                    draft_id,
                    validated_draft.model_dump_json(),
                    validated_draft.status.value,
                    now,
                    now,
                ),
            )
            self._record_event(connection, draft_id, "created", "agent", now)
        return StoredDraft(draft_id, validated_draft, now, now)

    def get_draft(self, draft_id: str) -> StoredDraft:
        """Read a saved draft by ID or raise a clear not-found error."""
        self._validate_id(draft_id)
        with self._connection() as connection:
            row = connection.execute(
                """SELECT draft_id,draft_json,status,created_at,updated_at
                FROM collections_message_drafts WHERE draft_id=?""",
                (draft_id,),
            ).fetchone()
        if row is None:
            raise DraftNotFoundError("Draft was not found")
        return self._stored_draft(row)

    def list_pending(self) -> list[StoredDraft]:
        """Return all drafts awaiting the named owner's decision."""
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT draft_id,draft_json,status,created_at,updated_at
                FROM collections_message_drafts
                WHERE status=?
                ORDER BY created_at,draft_id""",
                (DraftStatus.PENDING.value,),
            ).fetchall()
        return [self._stored_draft(row) for row in rows]

    def find_pending_action(
        self,
        customer_id: str,
        action: ActionType | None,
        invoice_ids: tuple[str, ...],
        source_id: str = "",
    ) -> StoredDraft | None:
        """Find a pending or approved draft so a later sweep won't duplicate it."""
        if not isinstance(customer_id, str) or not customer_id.strip():
            raise ValueError("customer_id must not be empty")
        if (
            not invoice_ids
            or any(not isinstance(item, str) or not item.strip() for item in invoice_ids)
            or len(invoice_ids) != len(set(invoice_ids))
        ):
            raise ValueError("invoice_ids must contain non-empty IDs")
        if action is None and (
            not isinstance(source_id, str) or not source_id.strip()
        ):
            raise ValueError("source_id is required for query-response drafts")
        target_ids = set(invoice_ids)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT draft_id,draft_json,status,created_at,updated_at
                FROM collections_message_drafts
                WHERE status IN (?,?)
                ORDER BY created_at,draft_id""",
                (DraftStatus.PENDING.value, DraftStatus.APPROVED.value),
            ).fetchall()
        for row in rows:
            stored = self._stored_draft(row)
            if (
                stored.draft.customer_id == customer_id
                and stored.draft.action == action
                and (
                    stored.draft.source_id == source_id
                    if action is None
                    else bool(target_ids.intersection(stored.draft.invoice_ids))
                )
            ):
                return stored
        return None

    def mark_sent(self, draft_id: str) -> StoredDraft:
        """Record a delivery confirmed by a separate, trusted sender."""
        self._validate_id(draft_id)
        with self._connection(write=True) as connection:
            row = connection.execute(
                """SELECT draft_id,draft_json,status,created_at,updated_at
                FROM collections_message_drafts WHERE draft_id=?""",
                (draft_id,),
            ).fetchone()
            if row is None:
                raise DraftNotFoundError("Draft was not found")
            stored = self._stored_draft(row)
            if stored.draft.status != DraftStatus.APPROVED:
                raise DraftStateError("Only an approved draft can be marked sent")
            now = self._now()
            sent_draft = self._validate_draft(
                {
                    **stored.draft.model_dump(),
                    "status": DraftStatus.SENT,
                }
            )
            connection.execute(
                """UPDATE collections_message_drafts
                SET draft_json=?,status=?,updated_at=?
                WHERE draft_id=? AND status=?""",
                (
                    sent_draft.model_dump_json(),
                    DraftStatus.SENT.value,
                    now,
                    draft_id,
                    DraftStatus.APPROVED.value,
                ),
            )
            self._record_event(connection, draft_id, "sent", "delivery_adapter", now)
        return StoredDraft(draft_id, sent_draft, stored.created_at, now)

    def approve(self, draft_id: str, owner_email: str) -> StoredDraft:
        """Record the configured owner's approval; does not send the message.

        The caller must pass the email from an authenticated identity, not from
        an editable request field.
        """
        return self._decide(draft_id, owner_email, approved=True)

    def reject(self, draft_id: str, owner_email: str) -> StoredDraft:
        """Record the configured owner's rejection from an authenticated identity."""
        return self._decide(draft_id, owner_email, approved=False)

    def get_approved_draft_for_sending(self, draft_id: str) -> StoredDraft:
        """Return a draft only after approval, for a separate sender to consume."""
        stored = self.get_draft(draft_id)
        if stored.draft.status != DraftStatus.APPROVED:
            raise DraftStateError("Only an owner-approved draft can be sent")
        return stored

    def list_events(self, draft_id: str) -> list[DraftEvent]:
        """Read the audit trail for one draft."""
        self._validate_id(draft_id)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT action,actor,created_at
                FROM collections_message_draft_events
                WHERE draft_id=? ORDER BY created_at,event_id""",
                (draft_id,),
            ).fetchall()
        if not rows:
            self.get_draft(draft_id)
            raise DraftStoreError("Draft audit events are missing")
        return [
            DraftEvent(
                action=row["action"],
                actor=row["actor"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def _decide(
        self,
        draft_id: str,
        owner_email: str,
        approved: bool,
    ) -> StoredDraft:
        self._validate_id(draft_id)
        self._require_owner(owner_email)
        if not isinstance(approved, bool):
            raise ValueError("approved must be a boolean")

        with self._connection(write=True) as connection:
            row = connection.execute(
                """SELECT draft_id,draft_json,status,created_at,updated_at
                FROM collections_message_drafts WHERE draft_id=?""",
                (draft_id,),
            ).fetchone()
            if row is None:
                raise DraftNotFoundError("Draft was not found")
            stored = self._stored_draft(row)
            if stored.draft.status != DraftStatus.PENDING:
                raise DraftStateError("Only pending drafts can be approved or rejected")

            new_status = DraftStatus.APPROVED if approved else DraftStatus.REJECTED
            updated_draft = self._validate_draft(
                {
                    **stored.draft.model_dump(),
                    "status": new_status,
                    "decided_by": self.owner_email,
                }
            )
            now = self._now()
            cursor = connection.execute(
                """UPDATE collections_message_drafts
                SET draft_json=?,status=?,updated_at=?
                WHERE draft_id=? AND status=?""",
                (
                    updated_draft.model_dump_json(),
                    new_status.value,
                    now,
                    draft_id,
                    DraftStatus.PENDING.value,
                ),
            )
            if cursor.rowcount != 1:
                raise DraftStateError("Draft decision was already recorded")
            self._record_event(
                connection,
                draft_id,
                "approved" if approved else "rejected",
                self.owner_email,
                now,
            )
        return StoredDraft(draft_id, updated_draft, stored.created_at, now)

    def _require_owner(self, owner_email: str) -> None:
        if (
            not isinstance(owner_email, str)
            or not owner_email.strip()
            or owner_email.strip().casefold() != self.owner_email.casefold()
        ):
            raise DraftAuthorizationError("Only the configured owner may decide this draft")

    @staticmethod
    def _validate_id(draft_id: str) -> None:
        if not isinstance(draft_id, str) or not draft_id.strip():
            raise ValueError("draft_id must not be empty")

    @staticmethod
    def _validate_draft(data: dict[str, object]) -> DraftMessage:
        try:
            return DraftMessage.model_validate(data)
        except ValidationError as exc:
            raise DraftStoreError("Draft data failed validation") from exc

    @staticmethod
    def _stored_draft(row: sqlite3.Row) -> StoredDraft:
        try:
            draft = DraftMessage.model_validate_json(row["draft_json"])
        except ValidationError as exc:
            raise DraftStoreError("Stored draft data is invalid") from exc
        if draft.status.value != row["status"]:
            raise DraftStoreError("Stored draft status does not match its record")
        return StoredDraft(
            draft_id=row["draft_id"],
            draft=draft,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _record_event(
        connection: sqlite3.Connection,
        draft_id: str,
        action: str,
        actor: str,
        created_at: str,
    ) -> None:
        connection.execute(
            """INSERT INTO collections_message_draft_events(
                event_id,draft_id,action,actor,created_at
            ) VALUES(?,?,?,?,?)""",
            (str(uuid4()), draft_id, action, actor, created_at),
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def _connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = None
        try:
            connection = sqlite3.connect(self.path, timeout=30)
            connection.row_factory = sqlite3.Row
            if write:
                # Lock before reading, so two simultaneous owner clicks cannot decide twice.
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.commit()
        except sqlite3.Error as exc:
            if connection is not None:
                connection.rollback()
            raise DraftStoreError("Could not access the message draft store") from exc
        finally:
            if connection is not None:
                connection.close()
