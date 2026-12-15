"""Backend-specific state guard for the shared Pre-Bill orchestrator."""

from agents.prebill.orchestrator import PrebillOrchestrator as SharedPrebillOrchestrator
from app.services.repository import InvoiceStateConflictError, Repository


class PrebillOrchestrator(SharedPrebillOrchestrator):
    def __init__(self, repository: Repository, agent=None):
        super().__init__(repository, agent)

    def _before_validation(self, invoice_id: str) -> None:
        if self.repository.get_invoice_review_status(invoice_id) == "released":
            raise InvoiceStateConflictError(
                "Released invoices cannot be revalidated."
            )
