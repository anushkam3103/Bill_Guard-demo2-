"""Shared orchestration for the root and integrated Pre-Bill APIs."""

from __future__ import annotations

from typing import Any

from .context import add_related_invoices
from .llm_agent import LLMPrebillAgent


class PrebillOrchestrator:
    """Load invoice evidence, call the agent, and persist its result."""

    def __init__(self, repository: Any, agent: Any | None = None):
        self.repository = repository
        self.agent = agent or LLMPrebillAgent()

    def check_invoice(self, invoice_id: str) -> dict[str, Any]:
        record = self.repository.get_invoice(invoice_id)
        if record is None:
            raise KeyError(invoice_id)
        self._before_validation(invoice_id)
        record = add_related_invoices(self.repository, record)
        result = self.agent.run(record).model_dump(mode="json")
        self.repository.save_prebill(invoice_id, result)
        return result

    def _before_validation(self, invoice_id: str) -> None:
        """Hook for API-specific state checks."""
