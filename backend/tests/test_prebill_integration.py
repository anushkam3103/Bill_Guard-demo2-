"""Integration tests for the shared LLM Pre-Bill agent."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(PROJECT_ROOT))

from agents.collections.llm_client import FakeLLMClient, LLMError
from agents.prebill.llm_agent import LLMPrebillAgent
from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import Repository


def review_answer(invoice_id: str) -> dict:
    return {
        "invoice_id": invoice_id,
        "decision": "needs_review",
        "severity": "high",
        "explanation": "Held for manual review.",
        "variances": [],
        "draft_fix": "A person must check this invoice before release.",
        "calculated_total": "0.00",
        "calculation_working": "Not completed.",
        "confidence": 0.0,
        "independently_verified": False,
    }


class PrebillCsvIntegrationTests(unittest.TestCase):
    def make_repository(self) -> tuple[tempfile.TemporaryDirectory[str], Repository]:
        directory = tempfile.TemporaryDirectory()
        repository = Repository(Path(directory.name) / "billguard.db")
        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        self.addCleanup(directory.cleanup)
        return directory, repository

    def test_model_failure_is_saved_as_needs_review(self) -> None:
        class FailingClient:
            def complete_json(self, *_args, **_kwargs):
                raise LLMError("Model is not configured.")

        _, repository = self.make_repository()
        result = PrebillOrchestrator(
            repository,
            agent=LLMPrebillAgent(client=FailingClient()),
        ).check_invoice("INV-0001")

        self.assertEqual(result["decision"], "needs_review")
        self.assertFalse(result["independently_verified"])
        self.assertEqual(
            repository.get_invoice_review_status("INV-0001"),
            "needs_review",
        )
        self.assertEqual(
            repository.get_latest_validation("INV-0001")["decision"],
            "needs_review",
        )

    def test_orchestrator_passes_related_invoice_facts_to_llm(self) -> None:
        _, repository = self.make_repository()
        invoice_id = "INV-0015"
        client = FakeLLMClient(
            [review_answer(invoice_id), review_answer(invoice_id)]
        )

        result = PrebillOrchestrator(
            repository,
            agent=LLMPrebillAgent(client=client),
        ).check_invoice(invoice_id)

        self.assertEqual(result["decision"], "needs_review")
        self.assertEqual(len(client.calls), 2)
        model_record = json.loads(client.calls[0][1])
        self.assertTrue(model_record["related_invoices"])
        self.assertTrue(model_record["related_invoices"][0]["lines"])
        self.assertNotIn("labels", model_record)
        self.assertNotIn(
            "total_invoiced_quantity",
            model_record["po"]["lines"][0],
        )

    def test_default_dataset_loads_from_data_improved(self) -> None:
        _, repository = self.make_repository()

        self.assertEqual(len(repository.list_invoices(limit=500)), 410)
        self.assertIsNotNone(repository.get_invoice("INV-0003"))


if __name__ == "__main__":
    unittest.main()
