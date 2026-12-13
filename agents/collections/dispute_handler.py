"""Route classified customer replies into safe collections follow-up work."""

import logging
from dataclasses import dataclass
from datetime import date
from enum import Enum

from agents.collections.payment_tracker import PaymentTracker, PaymentTrackerError
from agents.collections.schemas import ReplyCategory, ReplyClassification

logger = logging.getLogger(__name__)


class ReplyHandlingAction(str, Enum):
    """Non-sending route for the next component or human reviewer."""

    PREBILL_RECHECK = "prebill_recheck"
    WAIT_FOR_PROMISE = "wait_for_promise"
    VERIFY_PAYMENT = "verify_payment"
    PAYMENT_VERIFIED = "payment_verified"
    DRAFT_QUERY_RESPONSE = "draft_query_response"
    REASSESS_ACCOUNT = "reassess_account"
    NO_ACTION = "no_action"
    HUMAN_REVIEW = "human_review"


@dataclass(frozen=True)
class ReplyHandlingOutcome:
    """What should happen next; this handler never sends or marks anything paid."""

    customer_id: str
    invoice_id: str
    action: ReplyHandlingAction
    state_changed: bool = False
    promised_date: date | None = None
    reason: str = ""


class CustomerReplyHandler:
    """Update customer state and return a route based on a validated reply."""

    def __init__(
        self,
        payment_tracker: PaymentTracker,
        confidence_threshold: float = 0.80,
    ) -> None:
        if not 0 <= confidence_threshold <= 1:
            raise ValueError("confidence_threshold must be between 0 and 1")
        self._payment_tracker = payment_tracker
        self._confidence_threshold = confidence_threshold

    def handle(self, reply: ReplyClassification) -> ReplyHandlingOutcome:
        """Record safe reply state and choose a route without performing external writes."""
        if not reply.reply_id.strip() or not reply.customer_id.strip():
            return self._review(
                reply.customer_id,
                reply.invoice_id,
                "Reply or customer ID is missing; human review is required.",
            )
        if reply.confidence < self._confidence_threshold:
            logger.info("reply_handling_escalated reason=low_confidence")
            return self._review(
                reply.customer_id,
                reply.invoice_id,
                "Reply confidence is below the review threshold.",
            )

        if reply.category == ReplyCategory.DISPUTE:
            if not reply.invoice_id:
                return self._review(
                    reply.customer_id,
                    "",
                    "A dispute without an invoice ID cannot be sent for pre-bill recheck.",
                )
            try:
                changed = self._payment_tracker.record_dispute(
                    reply.customer_id, reply.invoice_id
                )
            except (PaymentTrackerError, ValueError):
                logger.warning("reply_handling_escalated reason=state_write_failed")
                return self._review(
                    reply.customer_id,
                    reply.invoice_id,
                    "Could not save dispute state; human review is required.",
                )
            # Pause repeat reminders first; orchestration performs the actual pre-bill rerun.
            return ReplyHandlingOutcome(
                customer_id=reply.customer_id,
                invoice_id=reply.invoice_id,
                action=ReplyHandlingAction.PREBILL_RECHECK,
                state_changed=changed,
                reason="Route the disputed invoice back through pre-bill validation.",
            )

        if reply.category == ReplyCategory.PROMISE_TO_PAY:
            if not reply.invoice_id or reply.promised_date is None:
                return self._review(
                    reply.customer_id,
                    reply.invoice_id,
                    "A promise must include an invoice and payment date to track.",
                )
            try:
                changed = self._payment_tracker.record_promise(
                    reply.customer_id,
                    reply.invoice_id,
                    reply.promised_date,
                )
            except (PaymentTrackerError, ValueError):
                logger.warning("reply_handling_escalated reason=state_write_failed")
                return self._review(
                    reply.customer_id,
                    reply.invoice_id,
                    "Could not save promise-to-pay state; human review is required.",
                )
            return ReplyHandlingOutcome(
                customer_id=reply.customer_id,
                invoice_id=reply.invoice_id,
                action=ReplyHandlingAction.WAIT_FOR_PROMISE,
                state_changed=changed,
                promised_date=reply.promised_date,
            )

        if reply.category == ReplyCategory.ALREADY_PAID:
            return ReplyHandlingOutcome(
                customer_id=reply.customer_id,
                invoice_id=reply.invoice_id,
                action=ReplyHandlingAction.VERIFY_PAYMENT,
                reason="Verify payment in the read-only business system before closing.",
            )

        if reply.category == ReplyCategory.QUERY:
            return ReplyHandlingOutcome(
                customer_id=reply.customer_id,
                invoice_id=reply.invoice_id,
                action=ReplyHandlingAction.DRAFT_QUERY_RESPONSE,
                reason="Prepare a response draft for owner review; do not send it here.",
            )

        return self._review(
            reply.customer_id,
            reply.invoice_id,
            "Reply category is not supported; human review is required.",
        )

    def handle_confirmed_missed_promise(
        self,
        customer_id: str,
        invoice_id: str,
    ) -> ReplyHandlingOutcome:
        """Clear a promise already confirmed missed and request a fresh assessment.

        The caller must determine that the promise was missed; this handler does
        not make a due-date decision or choose the next collections action.
        """
        try:
            state = self._payment_tracker.get_state(customer_id)
            if not state.promise_invoice_id and state.promise_date is None:
                return ReplyHandlingOutcome(
                    customer_id=customer_id,
                    invoice_id=invoice_id,
                    action=ReplyHandlingAction.NO_ACTION,
                    reason="No active promise remains; no repeated action is needed.",
                )
            if state.promise_invoice_id != invoice_id:
                return self._review(
                    customer_id,
                    invoice_id,
                    "Missed promise does not match the customer's tracked promise.",
                )
            changed = self._payment_tracker.clear_promise(customer_id, invoice_id)
        except (PaymentTrackerError, ValueError):
            logger.warning("reply_handling_escalated reason=state_read_or_write_failed")
            return self._review(
                customer_id,
                invoice_id,
                "Could not update missed-promise state; human review is required.",
            )

        if not changed:
            return ReplyHandlingOutcome(
                customer_id=customer_id,
                invoice_id=invoice_id,
                action=ReplyHandlingAction.NO_ACTION,
                reason="Promise was already cleared; no repeated action is needed.",
            )
        return ReplyHandlingOutcome(
            customer_id=customer_id,
            invoice_id=invoice_id,
            action=ReplyHandlingAction.REASSESS_ACCOUNT,
            state_changed=True,
            reason="Reassess the account before selecting the next collections step.",
        )

    @staticmethod
    def _review(
        customer_id: str,
        invoice_id: str,
        reason: str,
    ) -> ReplyHandlingOutcome:
        return ReplyHandlingOutcome(
            customer_id=customer_id,
            invoice_id=invoice_id,
            action=ReplyHandlingAction.HUMAN_REVIEW,
            reason=reason,
        )