"""Deterministic guardrails for model-selected collections actions."""

import logging
from dataclasses import dataclass

from agents.collections.payment_tracker import PaymentTracker, PaymentTrackerError
from agents.collections.schemas import (
    AccountAssessment,
    ActionType,
    CheckStatus,
)

logger = logging.getLogger(__name__)

DISPUTE_PAUSED_ACTIONS = {
    ActionType.REMINDER,
    ActionType.FIRM_REMINDER,
    ActionType.ESCALATION,
    ActionType.CALL_TASK,
}
ESCALATION_THRESHOLD_DAYS = 60


@dataclass(frozen=True)
class PolicyDecision:
    """The action policy allows, or a clear reason it needs human review."""

    action: ActionType
    allowed: bool
    reason: str = ""
    invoice_id: str = ""


class CollectionsPolicy:
    """Check hard collection rules without changing state or contacting customers."""

    def __init__(self, payment_tracker: PaymentTracker) -> None:
        self._payment_tracker = payment_tracker

    def evaluate(self, assessment: AccountAssessment) -> PolicyDecision:
        """Approve a verified action or stop it for a person with a reason."""
        # Correct arithmetic is necessary, but it doesn't make every action safe.
        if not isinstance(assessment, AccountAssessment):
            return self._review("Assessment has an invalid shape.")
        if assessment.check_status != CheckStatus.VERIFIED:
            return self._review("Assessment has not passed the independent check.")
        if assessment.next_action == ActionType.HUMAN_REVIEW:
            return self._review("The assessment already requires human review.")
        collection_actions = DISPUTE_PAUSED_ACTIONS
        if assessment.next_action in collection_actions and not any(
            invoice.days_overdue > 0 for invoice in assessment.invoices
        ):
            return self._review(
                "A collection action is not allowed before an invoice is overdue."
            )

        try:
            state = self._payment_tracker.get_state(assessment.customer_id)
        except (PaymentTrackerError, ValueError):
            logger.warning("collections_policy_escalated reason=state_read_failed")
            return self._review("Customer state could not be read; human review is required.")

        if state.dispute_open != bool(state.disputed_invoice_ids):
            logger.warning("collections_policy_escalated reason=dispute_state_inconsistent")
            return self._review("Stored dispute state is inconsistent; human review is required.")

        action = assessment.next_action
        threshold_invoice = next(
            (
                invoice
                for invoice in assessment.invoices
                if invoice.days_overdue >= ESCALATION_THRESHOLD_DAYS
            ),
            None,
        )
        reason = ""
        if threshold_invoice is not None and action != ActionType.ESCALATION:
            action = ActionType.ESCALATION
            reason = (
                f"Invoice {threshold_invoice.invoice_id} is at least "
                f"{ESCALATION_THRESHOLD_DAYS} days overdue; escalation is required."
            )
        if action in collection_actions and not any(
            invoice.days_overdue > 0 for invoice in assessment.invoices
        ):
            return self._review(
                "A collection action is not allowed before an invoice is overdue."
            )

        # Don't send a collector to chase payment while the billing issue is unresolved.
        if state.dispute_open and action in DISPUTE_PAUSED_ACTIONS:
            return self._review(
                "Collection reminders and call tasks are paused while a dispute is open."
            )

        for invoice in assessment.invoices:
            try:
                repeated = self._payment_tracker.has_taken_step(
                    assessment.customer_id,
                    invoice.invoice_id,
                    action,
                )
            except (PaymentTrackerError, ValueError):
                logger.warning("collections_policy_escalated reason=step_read_failed")
                return self._review(
                    "Prior collection steps could not be checked; human review is required."
                )
            if repeated:
                return self._review(
                    f"{action.value} was already taken for "
                    f"invoice {invoice.invoice_id}.",
                    invoice.invoice_id,
                )

        return PolicyDecision(action=action, allowed=True, reason=reason)

    @staticmethod
    def _review(reason: str, invoice_id: str = "") -> PolicyDecision:
        logger.info("collections_policy_escalated reason=human_review")
        return PolicyDecision(
            action=ActionType.HUMAN_REVIEW,
            allowed=False,
            reason=reason,
            invoice_id=invoice_id,
        )
