from __future__ import annotations

import json
import unittest

from agents.collections.llm_client import FakeLLMClient, LLMError
from agents.prebill.llm_agent import LLMPrebillAgent, model_input


def valid_invoice() -> dict:
    return {
        "invoice_id": "INV-TEST",
        "customer_id": "C-1",
        "invoice_number": "1001",
        "invoice_date": "2026-01-01",
        "due_date": "2026-01-31",
        "currency": "USD",
        "payment_terms": "Net 30",
        "po_number": "PO-1",
        "lines": [
            {
                "description": "Widget",
                "quantity": "2",
                "unit": "each",
                "unit_price": "10.00",
                "amount": "20.00",
                "po_line_id": "POL-1",
                "tax_rate": "0.00",
                "tax_amount": "0.00",
            }
        ],
        "freight": "0.00",
        "stated_total": "20.00",
        "acceptance_received": True,
        "acceptance": {"signed": True},
        "shipment": {"shipment_id": "SHIP-1"},
        "labels": [],
        "related_invoices": [],
        "po": {
            "terms": "Net 30",
            "freight_included": False,
            "lines": [
                {
                    "po_line_id": "POL-1",
                    "description": "Widget",
                    "quantity": "2",
                    "unit_price": "10.00",
                    "tax_rate": "0.00",
                    "total_invoiced_quantity": "2",
                }
            ],
        },
    }


def answer(**changes) -> dict:
    result = {
        "invoice_id": "INV-TEST",
        "decision": "passed",
        "severity": "none",
        "explanation": "Invoice matches the available evidence.",
        "variances": [],
        "draft_fix": "No correction required.",
        "calculated_total": "20.00",
        "calculation_working": "2 x 10.00 = 20.00",
        "confidence": 0.99,
        "independently_verified": False,
    }
    return {**result, **changes}


class LLMPrebillAgentTests(unittest.TestCase):
    def test_agreed_answer_is_checked_against_invoice_math(self) -> None:
        response = answer()
        client = FakeLLMClient([response, response])

        result = LLMPrebillAgent(client=client).run(valid_invoice())

        self.assertEqual(result.decision, "passed")
        self.assertTrue(result.independently_verified)
        self.assertEqual(len(client.calls), 2)

    def test_inconsistent_answers_hold_invoice_for_review(self) -> None:
        client = FakeLLMClient(
            [answer(), answer(explanation="A different answer.")]
        )

        result = LLMPrebillAgent(client=client).run(valid_invoice())

        self.assertEqual(result.decision, "needs_review")
        self.assertFalse(result.independently_verified)

    def test_model_cannot_pass_incorrect_total(self) -> None:
        response = answer(calculated_total="999.00")
        client = FakeLLMClient([response, response])

        result = LLMPrebillAgent(client=client).run(valid_invoice())

        self.assertEqual(result.decision, "flagged")
        self.assertFalse(result.independently_verified)

    def test_model_failure_holds_invoice_for_review(self) -> None:
        class FailingClient:
            def complete_json(self, *_args, **_kwargs):
                raise LLMError("Model is not configured.")

        result = LLMPrebillAgent(client=FailingClient()).run(valid_invoice())

        self.assertEqual(result.decision, "needs_review")
        self.assertFalse(result.independently_verified)

    def test_model_input_hides_labels_and_precomputed_po_totals(self) -> None:
        record = valid_invoice()
        record["labels"] = ["duplicate_invoice"]

        payload = json.loads(model_input(record))

        self.assertNotIn("labels", payload)
        self.assertNotIn(
            "total_invoiced_quantity",
            payload["po"]["lines"][0],
        )
        self.assertEqual(payload["related_invoices"], [])


if __name__ == "__main__":
    unittest.main()
