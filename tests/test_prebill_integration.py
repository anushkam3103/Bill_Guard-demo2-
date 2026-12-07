"""Integration tests for the pre-bill service and workspace CSV datasets."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import Repository

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class PrebillCsvIntegrationTests(unittest.TestCase):
    def make_repository(self) -> tuple[tempfile.TemporaryDirectory[str], Repository]:
        directory = tempfile.TemporaryDirectory()
        return directory, Repository(Path(directory.name) / "billguard.db")

    def test_improved_csv_invoice_passes_independent_checks(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        invoice = repository.get_invoice("INV-0001")
        self.assertIsNotNone(invoice)
        assert invoice is not None
        self.assertTrue(invoice["acceptance_received"])
        self.assertEqual(invoice["lines"][0]["po_line_id"], "PO-0001-L01")

        result = PrebillOrchestrator(repository).check_invoice("INV-0001")

        self.assertEqual(result["decision"], "passed")
        self.assertTrue(result["independently_verified"])

    def test_workspace_csvs_load_and_flag_seeded_variances(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data")

        self.assertEqual(len(repository.list_invoices(limit=500)), 400)
        result = PrebillOrchestrator(repository).check_invoice("INV-0003")

        self.assertEqual(result["decision"], "flagged")
        self.assertIn("price_mismatch", {item["code"] for item in result["variances"]})
        self.assertTrue(result["independently_verified"])

    def test_split_invoice_quantity_overbill_is_checked_against_po_total(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        result = PrebillOrchestrator(repository).check_invoice("INV-0015")

        self.assertIn("quantity_overbilled", {item["code"] for item in result["variances"]})
        self.assertTrue(result["independently_verified"])


if __name__ == "__main__":
    unittest.main()
