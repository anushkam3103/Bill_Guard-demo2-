"""Integration tests for the pre-bill service and workspace CSV datasets."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from app.agents.prebill_agent import PrebillAgent
from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import Repository

PROJECT_ROOT = Path(__file__).resolve().parents[2]

def fake_llm_calculation(prompt: str) -> str:
    payload = json.loads(prompt)
    calculations = []
    calculated_total = Decimal("0")
    for line in payload["lines"]:
        quantity = Decimal(line["quantity"])
        invoice_price = Decimal(line["invoice_unit_price"])
        invoice_tax_rate = Decimal(line["invoice_tax_rate"])
        invoice_tax = Decimal(line["invoice_tax_amount"])
        invoice_amount = Decimal(line["invoice_line_amount"])
        po_quantity = Decimal(line["po_quantity"])
        total_invoiced_quantity = Decimal(line["total_invoiced_quantity"])
        po_price = Decimal(line["po_unit_price"])
        po_tax_rate = Decimal(line["po_tax_rate"])
        subtotal = quantity * invoice_price
        expected_tax = (subtotal * po_tax_rate).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        expected_line_amount = (subtotal + invoice_tax).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        line_total = (subtotal + expected_tax).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        calculated_total += line_total
        variances = []

        def add_variance(code: str, amount: Decimal) -> None:
            variances.append(
                {
                    "code": code,
                    "amount": str(
                        amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    ),
                }
            )

        if line["quantity_check_required"] and total_invoiced_quantity > po_quantity:
            add_variance(
                "quantity_overbilled",
                (total_invoiced_quantity - po_quantity) * po_price,
            )
        if invoice_price != po_price:
            add_variance("price_mismatch", (invoice_price - po_price) * quantity)
        if invoice_tax_rate != po_tax_rate or invoice_tax != expected_tax:
            add_variance("tax_mismatch", invoice_tax - expected_tax)
        if invoice_amount != expected_line_amount:
            add_variance("line_amount_mismatch", invoice_amount - expected_line_amount)
        calculations.append(
            {
                "line_index": line["line_index"],
                "expected_tax": str(expected_tax),
                "expected_line_amount": str(expected_line_amount),
                "variances": variances,
            }
        )

    calculated_total = (calculated_total + Decimal(payload["freight"])).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    stated_total = Decimal(payload["stated_total"])
    total_mismatch = stated_total != calculated_total
    total_variance_amount = (
        str(
            (stated_total - calculated_total).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        if total_mismatch
        else None
    )
    return json.dumps(
        {
            "calculated_total": str(calculated_total),
            "calculation_working": "Mock LLM decimal calculation",
            "lines": calculations,
            "total_mismatch": total_mismatch,
            "total_variance_amount": total_variance_amount,
        }
    )


class PrebillCsvIntegrationTests(unittest.TestCase):
    def make_repository(self) -> tuple[tempfile.TemporaryDirectory[str], Repository]:
        directory = tempfile.TemporaryDirectory()
        return directory, Repository(Path(directory.name) / "billguard.db")

    def make_orchestrator(self, repository: Repository) -> PrebillOrchestrator:
        return PrebillOrchestrator(
            repository,
            agent=PrebillAgent(llm_completion=fake_llm_calculation),
        )

    @staticmethod
    def create_invoice_copy(
        repository: Repository,
        source: dict[str, Any],
        invoice_id: str,
        invoice_number: str,
    ) -> dict[str, Any]:
        fields = (
            "customer_id",
            "invoice_date",
            "due_date",
            "currency",
            "payment_terms",
            "po_number",
            "lines",
            "freight",
            "stated_total",
            "shipment_id",
            "acceptance_id",
            "acceptance_received",
        )
        invoice = {field: source[field] for field in fields}
        invoice["invoice_id"] = invoice_id
        invoice["invoice_number"] = invoice_number
        return repository.create_invoice(invoice)

    def test_improved_csv_invoice_passes_with_llm_calculations(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        invoice = repository.get_invoice("INV-0001")
        self.assertIsNotNone(invoice)
        assert invoice is not None
        self.assertTrue(invoice["acceptance_received"])
        self.assertEqual(invoice["currency"], "INR")
        self.assertEqual(invoice["lines"][0]["po_line_id"], "PO-0001-L01")
        self.assertEqual(invoice["labels"], [])

        result = self.make_orchestrator(repository).check_invoice("INV-0001")

        self.assertEqual(result["decision"], "passed")
        self.assertFalse(result["independently_verified"])

    def test_duplicate_invoice_is_detected_with_reversed_id_order(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        original = repository.get_invoice("INV-0001")
        self.assertIsNotNone(original)
        assert original is not None
        self.assertEqual(original["labels"], [])

        duplicate_id = "A-DUPLICATE-INV-0001"
        self.create_invoice_copy(
            repository,
            original,
            duplicate_id,
            original["invoice_number"],
        )

        duplicate = repository.get_invoice(duplicate_id)
        self.assertIsNotNone(duplicate)
        assert duplicate is not None
        self.assertEqual(duplicate["labels"], ["duplicate_invoice"])

        result = self.make_orchestrator(repository).check_invoice(duplicate_id)
        variance_codes = {item["code"] for item in result["variances"]}
        self.assertEqual(result["decision"], "flagged")
        self.assertIn("duplicate_invoice", variance_codes)

    def test_same_invoice_number_for_another_customer_is_not_duplicate(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        original = repository.get_invoice("INV-0001")
        self.assertIsNotNone(original)
        assert original is not None

        other_invoice_summary = next(
            invoice
            for invoice in repository.list_invoices(limit=500)
            if invoice["customer_id"] != original["customer_id"]
        )
        other_customer_invoice = repository.get_invoice(
            other_invoice_summary["invoice_id"]
        )
        self.assertIsNotNone(other_customer_invoice)
        assert other_customer_invoice is not None

        cross_customer_id = "A-CROSS-CUSTOMER-INVOICE"
        self.create_invoice_copy(
            repository,
            other_customer_invoice,
            cross_customer_id,
            original["invoice_number"],
        )

        cross_customer_invoice = repository.get_invoice(cross_customer_id)
        self.assertIsNotNone(cross_customer_invoice)
        assert cross_customer_invoice is not None
        self.assertNotEqual(
            cross_customer_invoice["customer_id"], original["customer_id"]
        )
        self.assertEqual(cross_customer_invoice["labels"], [])

    def test_workspace_csvs_load_and_flag_seeded_variances(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data")

        self.assertEqual(len(repository.list_invoices(limit=500)), 400)
        result = self.make_orchestrator(repository).check_invoice("INV-0003")

        self.assertEqual(result["decision"], "flagged")
        self.assertIn("price_mismatch", {item["code"] for item in result["variances"]})
        self.assertFalse(result["independently_verified"])

    def test_split_invoice_quantity_overbill_is_checked_against_po_total(self) -> None:
        temporary_directory, repository = self.make_repository()
        self.addCleanup(temporary_directory.cleanup)

        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        result = self.make_orchestrator(repository).check_invoice("INV-0015")

        self.assertIn("quantity_overbilled", {item["code"] for item in result["variances"]})
        self.assertFalse(result["independently_verified"])

    def test_llm_calculation_is_used_without_local_recalculation(self) -> None:
        received_prompts: list[str] = []
        response = {
            "calculated_total": "999.00",
            "calculation_working": "LLM supplied calculation",
            "lines": [
                {
                    "line_index": 0,
                    "expected_tax": "1.20",
                    "expected_line_amount": "13.20",
                    "variances": [],
                }
            ],
            "total_mismatch": True,
            "total_variance_amount": "-983.80",
        }

        def fake_completion(prompt: str) -> str:
            received_prompts.append(prompt)
            return json.dumps(response)

        record = {
            "invoice_id": "INV-TEST",
            "customer_id": "CUSTOMER-TEST",
            "invoice_number": "NUMBER-TEST",
            "invoice_date": "2026-01-01",
            "due_date": "2026-02-01",
            "currency": "INR",
            "payment_terms": "Net 30",
            "lines": [
                {
                    "description": "Widget",
                    "quantity": "3",
                    "unit": "each",
                    "unit_price": "4.00",
                    "amount": "13.20",
                    "po_line_id": "PO-TEST-L01",
                    "tax_rate": "0.10",
                    "tax_amount": "1.20",
                }
            ],
            "freight": "2.00",
            "stated_total": "15.20",
            "po_number": "PO-TEST",
            "acceptance_received": True,
            "acceptance": {"signed": True},
            "shipment": {},
            "labels": [],
            "po": {
                "terms": "Net 30",
                "freight_included": False,
                "lines": [
                    {
                        "po_line_id": "PO-TEST-L01",
                        "description": "Widget",
                        "quantity": "2",
                        "unit_price": "3.00",
                        "tax_rate": "0.10",
                        "total_invoiced_quantity": "3",
                    }
                ],
            },
        }

        result = PrebillAgent(llm_completion=fake_completion).run(record)

        self.assertEqual(result.calculated_total, Decimal("999.00"))
        self.assertEqual(result.variances[-1].amount, Decimal("-983.80"))
        self.assertFalse(result.independently_verified)
        self.assertEqual(json.loads(received_prompts[0])["currency"], "INR")
        self.assertNotIn("INV-TEST", received_prompts[0])
        self.assertNotIn("CUSTOMER-TEST", received_prompts[0])
        self.assertNotIn("Widget", received_prompts[0])

    def test_invalid_llm_calculation_response_is_reported(self) -> None:
        record = {
            "invoice_id": "INV-TEST",
            "customer_id": "CUSTOMER-TEST",
            "invoice_number": "NUMBER-TEST",
            "invoice_date": "2026-01-01",
            "due_date": "2026-02-01",
            "payment_terms": "Net 30",
            "lines": [],
            "freight": "0.00",
            "stated_total": "0.00",
            "po_number": "PO-TEST",
            "acceptance_received": True,
            "acceptance": {"signed": True},
            "shipment": {},
            "labels": [],
            "po": {
                "terms": "Net 30",
                "freight_included": False,
                "lines": [{"description": "Widget", "quantity": "1", "unit_price": "1"}],
            },
        }
        agent = PrebillAgent(llm_completion=lambda _: '{"calculated_total": 0}')

        with self.assertRaisesRegex(RuntimeError, "invalid invoice calculation response"):
            agent.run(record)


if __name__ == "__main__":
    unittest.main()
