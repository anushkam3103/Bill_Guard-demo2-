from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.agents.mock_agent import MockAgent
from app.config import get_settings
from app.domain.models import CustomerReply
from app.services.repository import Repository


# coordinate bounded agent work and keep every write action approval-gated.
class BillGuardOrchestrator:
    """Coordinates bounded agent tasks; all write actions remain approval-gated."""

    # set up this adapter or service and check its required configuration.
    def __init__(self, repository: Repository, agent: Any | None = None):
        self.repository = repository
        # check for missing data before continuing.
        if agent is None:
            settings = get_settings()
            # check whether this value matches what I need here.
            if settings.agent_mode == "adk":
                from app.agents.adk_runtime import AdkAgent

                agent = AdkAgent(settings)
            # check whether this value matches what I need here.
            elif settings.agent_mode == "mock":
                agent = MockAgent()
            else:
                raise ValueError(f"Unsupported AGENT_MODE: {settings.agent_mode}")
        self.agent = agent

    # run the pre-bill check here, then turn missing or bad results into an API response.
    def check_invoice(self, invoice_id: str) -> dict[str, Any]:
        record = self.repository.get_invoice(invoice_id)
        # check for missing data before continuing.
        if record is None:
            raise KeyError(invoice_id)
        result = self.agent.prebill(record)
        payload = result.model_dump(mode="json")
        self.repository.save_prebill(invoice_id, payload)
        return payload

    # run the collections sweep and return the drafts for someone to review.
    def collections_sweep(self) -> list[dict[str, Any]]:
        records = self.repository.collections_inputs()
        record_by_invoice = {record["invoice_id"]: record for record in records}
        drafts = self.agent.collection_drafts(records)
        payloads = []
        # go through each item one at a time.
        for draft in drafts:
            record = record_by_invoice.get(draft.invoice_id)
            # check for missing data before continuing.
            if record is None:
                draft.status = "needs_review"
                draft.action = "review_required"
                draft.message = "Agent referenced an invoice outside the released open-item set."
            else:
                expected_days = max(0, (date.today() - record["due_date"]).days)
                expected_dso = round(
                    sum(record["payment_history"]) / max(1, len(record["payment_history"]))
                )
                expected_bucket = _ageing_bucket(expected_days)
                # check this condition before deciding what to do next.
                if (
                    draft.days_overdue != expected_days
                    or draft.ageing_bucket != expected_bucket
                    or draft.dso_days != expected_dso
                    or not draft.calculation_working.strip()
                    or not draft.risk_rationale.strip()
                ):
                    draft.status = "needs_review"
                    draft.action = "review_required"
                    draft.message = (
                        f"{draft.message} Independent calculation verification failed; "
                        "no customer message will be sent."
                    )
            payloads.append(draft.model_dump(mode="json"))
        self.repository.save_collection_drafts(payloads)
        return payloads

    # classify and save a customer reply, with special handling when it is a dispute.
    def process_reply(self, reply_id: str) -> dict[str, Any]:
        record = self.repository.get_reply(reply_id)
        # check for missing data before continuing.
        if record is None:
            raise KeyError(reply_id)
        # check this condition before deciding what to do next.
        if record["processed_at"]:
            raise ValueError("This reply has already been processed.")
        reply = CustomerReply(
            reply_id=record["reply_id"],
            customer_id=record["customer_id"],
            invoice_id=record["invoice_id"],
            text=record["text"],
            received_at=datetime.fromisoformat(record["received_at"]),
        )
        result = self.agent.classify_reply(reply)
        payload = result.model_dump(mode="json")
        self.repository.save_reply_result(reply_id, record["customer_id"], payload)
        # check whether this value matches what I need here.
        if payload["classification"] == "dispute":
            payload["prebill_result"] = self.check_invoice(record["invoice_id"])
        return payload


# use json_default here to keep this part of the logic easy to find and reuse.
def json_default(value: Any) -> Any:
    # check this condition before deciding what to do next.
    if isinstance(value, (date, Decimal)):
        return str(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


# put overdue days into the same ageing bucket used in the collections logic.
def _ageing_bucket(days_overdue: int) -> str:
    # check this condition before deciding what to do next.
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    # check this condition before deciding what to do next.
    if days_overdue <= 90:
        return "61-90"
    return "90+"
