from typing import Any

from app.agents.prebill_agent import PrebillAgent
from app.services.repository import InvoiceStateConflictError, Repository


class PrebillOrchestrator:
    """Runs Stage 1 checks and persists review decisions."""

    def __init__(self, repository: Repository, agent: Any | None = None):
        self.repository = repository
        self.agent = agent or PrebillAgent()

    def check_invoice(self, invoice_id: str) -> dict[str, Any]:
        record = self.repository.get_invoice(invoice_id)
        if record is None:
            raise KeyError(invoice_id)
        if self.repository.get_invoice_review_status(invoice_id) == "released":
            raise InvoiceStateConflictError(
                "Released invoices cannot be revalidated."
            )
        result = self.agent.run(record).model_dump(mode="json")
        self.repository.save_prebill(invoice_id, result)
        return result
