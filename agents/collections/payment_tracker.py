"""SQLite-backed customer state for collections sweeps and reply handling."""

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from pydantic import ValidationError

from agents.collections.schemas import ActionType, CustomerState
from app.config import DATABASE_PATH


class PaymentTrackerError(Exception):
    """The state store could not safely read or persist customer state."""


class ActivePromiseConflictError(PaymentTrackerError):
    """A customer already has an active promise for a different invoice."""


class PaymentTracker:
    """Persist customer collection state in the application's SQLite database."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path or DATABASE_PATH)
        if not self.path.is_absolute():
            self.path = Path.cwd() / self.path
        self.initialize()

    def initialize(self) -> None:
        """Create the state table without disturbing the application's other tables."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PaymentTrackerError("Could not prepare the collections state store") from exc

        with self._connection(write=True) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS collections_customer_state (
                    customer_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )

    def get_state(self, customer_id: str) -> CustomerState:
        """Load a customer's state, or return a clean initial state if new."""
        self._validate_identifier(customer_id, "customer_id")
        with self._connection() as connection:
            return self._load_state(connection, customer_id)

    def save_state(self, state: CustomerState) -> None:
        """Replace one customer's persisted state with a validated snapshot."""
        self._validate_identifier(state.customer_id, "customer_id")
        with self._connection(write=True) as connection:
            self._save_state(connection, state)

    def has_taken_step(
        self,
        customer_id: str,
        invoice_id: str,
        action: ActionType,
    ) -> bool:
        """Check whether an action for this invoice was already completed."""
        step = self._step_key(invoice_id, action)
        return step in self.get_state(customer_id).steps_taken

    def has_processed_reply(self, customer_id: str, reply_id: str) -> bool:
        """Check whether an inbound reply has already been handled."""
        self._validate_identifier(reply_id, "reply_id")
        return reply_id in self.get_state(customer_id).processed_reply_ids

    def record_processed_reply(self, customer_id: str, reply_id: str) -> bool:
        """Remember a handled reply once so later sweeps don't repeat its work."""
        self._validate_identifier(customer_id, "customer_id")
        self._validate_identifier(reply_id, "reply_id")
        with self._connection(write=True) as connection:
            state = self._load_state(connection, customer_id)
            if reply_id in state.processed_reply_ids:
                return False
            self._save_state(
                connection,
                state.model_copy(
                    update={
                        "processed_reply_ids": [
                            *state.processed_reply_ids,
                            reply_id,
                        ]
                    }
                ),
            )
            return True

    def record_completed_action(
        self,
        customer_id: str,
        invoice_id: str,
        action: ActionType,
        action_date: date,
    ) -> bool:
        """Record a completed customer action once; return False for duplicates.

        Call this only after the human-approved action has actually been completed,
        not when an email draft is merely created or approved.
        """
        return bool(
            self.record_completed_actions(
                customer_id,
                (invoice_id,),
                action,
                action_date,
            )
        )

    def record_completed_actions(
        self,
        customer_id: str,
        invoice_ids: tuple[str, ...] | list[str],
        action: ActionType,
        action_date: date,
    ) -> int:
        """Record completed actions for several invoices in one state update."""
        self._validate_identifier(customer_id, "customer_id")
        if not invoice_ids or len(invoice_ids) != len(set(invoice_ids)):
            raise ValueError("invoice_ids must be non-empty and unique")
        steps = [self._step_key(invoice_id, action) for invoice_id in invoice_ids]
        if action in (ActionType.NO_ACTION, ActionType.HUMAN_REVIEW):
            raise ValueError("Only completed collection actions can be recorded")

        with self._connection(write=True) as connection:
            state = self._load_state(connection, customer_id)
            existing = set(state.steps_taken)
            new_steps = [step for step in steps if step not in existing]
            if not new_steps:
                return 0

            updated_state = state.model_copy(
                update={
                    "steps_taken": [*state.steps_taken, *new_steps],
                    "last_action": action,
                    "last_action_date": action_date,
                }
            )
            self._save_state(connection, updated_state)
            return len(new_steps)

    def record_promise(
        self,
        customer_id: str,
        invoice_id: str,
        promised_date: date,
    ) -> bool:
        """Remember a promise-to-pay and make repeated replies idempotent."""
        self._validate_identifier(customer_id, "customer_id")
        self._validate_identifier(invoice_id, "invoice_id")
        with self._connection(write=True) as connection:
            state = self._load_state(connection, customer_id)
            if bool(state.promise_invoice_id) != (state.promise_date is not None):
                raise PaymentTrackerError("Stored promise state is incomplete")
            if (
                state.promise_invoice_id == invoice_id
                and state.promise_date == promised_date
            ):
                return False
            # CustomerState tracks one active promise; do not lose another invoice's follow-up.
            if state.promise_invoice_id and state.promise_invoice_id != invoice_id:
                raise ActivePromiseConflictError(
                    "Customer already has an active promise for another invoice"
                )
            updated_state = state.model_copy(
                update={
                    "promise_invoice_id": invoice_id,
                    "promise_date": promised_date,
                }
            )
            self._save_state(connection, updated_state)
            return True

    def clear_promise(self, customer_id: str, invoice_id: str) -> bool:
        """Clear a tracked promise after its missed-payment follow-up is confirmed."""
        self._validate_identifier(customer_id, "customer_id")
        self._validate_identifier(invoice_id, "invoice_id")
        with self._connection(write=True) as connection:
            state = self._load_state(connection, customer_id)
            if state.promise_invoice_id != invoice_id or state.promise_date is None:
                return False
            updated_state = state.model_copy(
                update={"promise_invoice_id": "", "promise_date": None}
            )
            self._save_state(connection, updated_state)
            return True

    def record_dispute(self, customer_id: str, invoice_id: str) -> bool:
        """Mark an invoice disputed so the next sweep can pause its reminders."""
        self._validate_identifier(customer_id, "customer_id")
        self._validate_identifier(invoice_id, "invoice_id")
        with self._connection(write=True) as connection:
            state = self._load_state(connection, customer_id)
            if invoice_id in state.disputed_invoice_ids:
                return False
            updated_state = state.model_copy(
                update={
                    "dispute_open": True,
                    "disputed_invoice_ids": [
                        *state.disputed_invoice_ids,
                        invoice_id,
                    ],
                }
            )
            self._save_state(connection, updated_state)
            return True

    def resolve_dispute(self, customer_id: str, invoice_id: str) -> bool:
        """Clear one resolved dispute without clearing other open disputes."""
        self._validate_identifier(customer_id, "customer_id")
        self._validate_identifier(invoice_id, "invoice_id")
        with self._connection(write=True) as connection:
            state = self._load_state(connection, customer_id)
            if invoice_id not in state.disputed_invoice_ids:
                return False
            remaining_disputes = [
                disputed_id
                for disputed_id in state.disputed_invoice_ids
                if disputed_id != invoice_id
            ]
            updated_state = state.model_copy(
                update={
                    "dispute_open": bool(remaining_disputes),
                    "disputed_invoice_ids": remaining_disputes,
                }
            )
            self._save_state(connection, updated_state)
            return True

    @staticmethod
    def _step_key(invoice_id: str, action: ActionType) -> str:
        PaymentTracker._validate_identifier(invoice_id, "invoice_id")
        if not isinstance(action, ActionType):
            raise ValueError("action must be an ActionType")
        return f"{invoice_id}:{action.value}"

    @staticmethod
    def _validate_identifier(value: str, field: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must not be empty")

    @contextmanager
    def _connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = None
        try:
            connection = sqlite3.connect(self.path, timeout=30)
            connection.row_factory = sqlite3.Row
            if write:
                # Lock before reading state so concurrent sweeps cannot both add a step.
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.commit()
        except sqlite3.Error as exc:
            if connection is not None:
                connection.rollback()
            raise PaymentTrackerError("Could not access the collections state store") from exc
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def _load_state(
        connection: sqlite3.Connection,
        customer_id: str,
    ) -> CustomerState:
        row = connection.execute(
            """SELECT state_json FROM collections_customer_state
            WHERE customer_id=?""",
            (customer_id,),
        ).fetchone()
        if row is None:
            return CustomerState(customer_id=customer_id)

        try:
            state = CustomerState.model_validate_json(row["state_json"])
        except ValidationError as exc:
            raise PaymentTrackerError(
                f"Stored state is invalid for customer {customer_id}"
            ) from exc
        if state.customer_id != customer_id:
            raise PaymentTrackerError(
                f"Stored state identity does not match customer {customer_id}"
            )
        return state

    @staticmethod
    def _save_state(
        connection: sqlite3.Connection,
        state: CustomerState,
    ) -> None:
        connection.execute(
            """INSERT INTO collections_customer_state(customer_id,state_json,updated_at)
            VALUES(?,?,?)
            ON CONFLICT(customer_id) DO UPDATE SET
                state_json=excluded.state_json,
                updated_at=excluded.updated_at""",
            (
                state.customer_id,
                state.model_dump_json(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )