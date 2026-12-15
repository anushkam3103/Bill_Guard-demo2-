from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(PROJECT_ROOT))

from app.main import create_app
from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import (
    SCHEMA,
    InvoiceStateConflictError,
    Repository,
)

API_KEY = "test-api-key"


class BackendApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        repository = Repository(Path(self.temporary_directory.name) / "billguard.db")
        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        self.app = create_app(repository=repository, api_key=API_KEY)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-API-Key": API_KEY}

    def test_versioned_reference_endpoints_and_pagination(self) -> None:
        customers = self.client.get(
            "/api/v1/customers?limit=2&offset=0", headers=self.headers
        )
        self.assertEqual(customers.status_code, 200)
        self.assertEqual(customers.json()["count"], 2)
        self.assertEqual(len(customers.json()["items"]), 2)

        customer_id = customers.json()["items"][0]["customer_id"]
        customer = self.client.get(
            f"/api/v1/customers/{customer_id}", headers=self.headers
        )
        self.assertEqual(customer.status_code, 200)
        self.assertEqual(customer.json()["customer_id"], customer_id)

        purchase_orders = self.client.get(
            "/api/v1/purchase-orders?limit=1", headers=self.headers
        )
        self.assertEqual(purchase_orders.status_code, 200)
        self.assertEqual(purchase_orders.json()["count"], 1)

    def test_model_error_holds_invoice_for_review(self) -> None:
        from agents.collections.llm_client import LLMError
        from agents.prebill.llm_agent import LLMPrebillAgent

        class FailingClient:
            @staticmethod
            def complete_json(system_prompt: str, user_prompt: str, purpose: str):
                raise LLMError("Model is not configured.")

        self.app.state.orchestrator = PrebillOrchestrator(
            self.app.state.repository,
            agent=LLMPrebillAgent(client=FailingClient()),
        )
        versioned = self.client.post(
            "/api/v1/invoices/INV-0001/validate", headers=self.headers
        )
        self.assertEqual(versioned.status_code, 200)
        self.assertEqual(versioned.json()["decision"], "needs_review")
        self.assertEqual(
            self.app.state.repository.get_latest_validation("INV-0001")["result"][
                "decision"
            ],
            "needs_review",
        )

        legacy = self.client.post(
            "/api/invoices/INV-0001/check", headers=self.headers
        )
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.json()["decision"], "needs_review")

    def test_customer_and_purchase_order_writes(self) -> None:
        customer = {
            "customer_id": "CUST-API-001",
            "customer_name": "API Test Customer",
            "region": "West",
            "city": "Pune",
            "country": "India",
            "currency": "INR",
            "historical_avg_days_to_pay": 30,
        }
        created_customer = self.client.post(
            "/api/v1/customers", headers=self.headers, json=customer
        )
        self.assertEqual(created_customer.status_code, 201)
        customer["city"] = "Mumbai"
        updated_customer = self.client.put(
            "/api/v1/customers/CUST-API-001",
            headers=self.headers,
            json={key: value for key, value in customer.items() if key != "customer_id"},
        )
        self.assertEqual(updated_customer.status_code, 200)
        self.assertEqual(updated_customer.json()["city"], "Mumbai")

        purchase_order = {
            "po_number": "PO-API-001",
            "customer_id": "CUST-API-001",
            "terms": "Net 30",
            "freight_included": False,
            "lines": [
                {
                    "po_line_id": "PO-API-001-L01",
                    "description": "Widget",
                    "quantity": "10",
                    "unit": "each",
                    "unit_price": "5.00",
                    "tax_rate": "0.10",
                }
            ],
        }
        created_po = self.client.post(
            "/api/v1/purchase-orders",
            headers=self.headers,
            json=purchase_order,
        )
        self.assertEqual(created_po.status_code, 201)
        purchase_order["terms"] = "Net 45"
        po_write = {key: value for key, value in purchase_order.items() if key != "po_number"}
        updated_po = self.client.put(
            "/api/v1/purchase-orders/PO-API-001",
            headers=self.headers,
            json=po_write,
        )
        self.assertEqual(updated_po.status_code, 200)
        self.assertEqual(updated_po.json()["terms"], "Net 45")

        protected_po = self.client.put(
            "/api/v1/purchase-orders/PO-0001",
            headers=self.headers,
            json={
                "customer_id": "CUST-0013",
                "terms": "Net 45",
                "freight_included": False,
                "lines": [
                    {
                        "po_line_id": "PO-0001-L01",
                        "description": "Widget",
                        "quantity": "1",
                        "unit": "each",
                        "unit_price": "5.00",
                    }
                ],
            },
        )
        self.assertEqual(protected_po.status_code, 409)

    def test_payment_and_collection_activity_are_persisted(self) -> None:
        payment = self.client.post(
            "/api/v1/payments",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "amount": "125.50",
                "currency": "INR",
                "paid_at": datetime.now(UTC).isoformat(),
                "method": "bank_transfer",
                "reference": "PAY-TEST-1",
            },
        )
        self.assertEqual(payment.status_code, 201)
        payment_id = payment.json()["payment_id"]

        listed_payments = self.client.get(
            "/api/v1/payments?invoice_id=INV-0001", headers=self.headers
        )
        self.assertEqual(listed_payments.status_code, 200)
        self.assertEqual(listed_payments.json()["items"][0]["payment_id"], payment_id)

        wrong_currency = self.client.post(
            "/api/v1/payments",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "amount": "10.00",
                "currency": "USD",
                "paid_at": datetime.now(UTC).isoformat(),
            },
        )
        self.assertEqual(wrong_currency.status_code, 409)

        activity = self.client.post(
            "/api/v1/collections",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "activity_type": "email",
                "status": "scheduled",
                "notes": "Send payment reminder",
            },
        )
        self.assertEqual(activity.status_code, 201)
        activity_id = activity.json()["activity_id"]
        fetched_activity = self.client.get(
            f"/api/v1/collections/{activity_id}", headers=self.headers
        )
        self.assertEqual(fetched_activity.status_code, 200)
        self.assertEqual(fetched_activity.json()["invoice_id"], "INV-0001")
        updated_activity = self.client.patch(
            f"/api/v1/collections/{activity_id}",
            headers=self.headers,
            json={"status": "completed", "outcome": "Reminder sent"},
        )
        self.assertEqual(updated_activity.status_code, 200)
        self.assertEqual(updated_activity.json()["status"], "completed")

    def test_invoice_creation_and_validation_result_endpoint(self) -> None:
        created = self.client.post(
            "/api/v1/invoices",
            headers=self.headers,
            json={
                "invoice_id": "INV-API-001",
                "customer_id": "CUST-0013",
                "invoice_number": "IN-API-001",
                "invoice_date": "2026-03-04",
                "due_date": "2026-04-18",
                "currency": "INR",
                "payment_terms": "45 days",
                "po_number": "PO-0001",
                "lines": [
                    {
                        "description": "Widget",
                        "quantity": "1",
                        "unit": "each",
                        "unit_price": "10.00",
                        "amount": "10.00",
                    }
                ],
                "freight": "0.00",
                "stated_total": "10.00",
                "acceptance_received": False,
            },
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["invoice_id"], "INV-API-001")
        self.assertEqual(created.json()["currency"], "INR")

        self.assertEqual(
            self.client.get(
                "/api/v1/invoices/INV-API-001/validation", headers=self.headers
            ).status_code,
            404,
        )

    def test_invoice_requires_customer_to_match_its_po(self) -> None:
        response = self.client.post(
            "/api/v1/invoices",
            headers=self.headers,
            json={
                "invoice_id": "INV-API-MISMATCH",
                "customer_id": "CUST-0001",
                "invoice_number": "IN-API-MISMATCH",
                "invoice_date": "2026-03-04",
                "due_date": "2026-04-18",
                "currency": "INR",
                "payment_terms": "45 days",
                "po_number": "PO-0001",
                "lines": [
                    {
                        "description": "Widget",
                        "quantity": "1",
                        "unit": "each",
                        "unit_price": "10.00",
                        "amount": "10.00",
                    }
                ],
                "freight": "0.00",
                "stated_total": "10.00",
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "conflict")

    def test_validation_results_and_approval_records(self) -> None:
        repository = self.app.state.repository
        result = {
            "invoice_id": "INV-0001",
            "decision": "passed",
            "severity": "none",
            "explanation": "Matches the purchase order.",
            "variances": [],
            "draft_fix": "No correction required.",
            "calculated_total": "33510.40",
            "calculation_working": "LLM result",
            "confidence": 0.99,
            "independently_verified": False,
        }
        repository.save_prebill("INV-0001", result)

        validation = self.client.get(
            "/api/v1/invoices/INV-0001/validation", headers=self.headers
        )
        self.assertEqual(validation.status_code, 200)
        self.assertEqual(validation.json()["result"]["decision"], "passed")

        approval = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "owner_email": "owner@example.test",
                "note": "Reviewed for release",
            },
        )
        self.assertEqual(approval.status_code, 201)
        self.assertEqual(approval.json()["invoice_id"], "INV-0001")

        repeated_approval = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "owner_email": "owner@example.test",
                "note": "Reviewed for release",
            },
        )
        self.assertEqual(repeated_approval.status_code, 409)

        legacy_repeat = self.client.post(
            "/api/invoices/INV-0001/approve-release",
            headers=self.headers,
            json={
                "owner_email": "owner@example.test",
                "note": "Reviewed for release",
            },
        )
        self.assertEqual(legacy_repeat.status_code, 409)

        approvals = self.client.get(
            "/api/v1/approvals?invoice_id=INV-0001", headers=self.headers
        )
        self.assertEqual(approvals.status_code, 200)
        self.assertEqual(approvals.json()["count"], 1)

    def test_flagged_invoice_cannot_be_approved(self) -> None:
        repository = self.app.state.repository
        repository.save_prebill("INV-0001", {"decision": "flagged"})

        response = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "owner_email": "owner@example.test",
                "note": "Attempt to release flagged invoice",
            },
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(repository.list_approvals(invoice_id="INV-0001"), [])
        self.assertEqual(repository.get_invoice_review_status("INV-0001"), "flagged")

    def test_released_invoice_cannot_be_revalidated_or_overwritten(self) -> None:
        repository = self.app.state.repository
        repository.save_prebill("INV-0001", {"decision": "passed"})
        approval = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=self.headers,
            json={
                "invoice_id": "INV-0001",
                "owner_email": "owner@example.test",
                "note": "Reviewed for release",
            },
        )
        self.assertEqual(approval.status_code, 201)
        previous_validation = repository.get_latest_validation("INV-0001")
        self.assertIsNotNone(previous_validation)
        assert previous_validation is not None

        class UnexpectedAgent:
            def run(self, record):
                raise AssertionError("A released invoice must not be revalidated.")

        self.app.state.orchestrator = PrebillOrchestrator(
            repository,
            agent=UnexpectedAgent(),
        )
        response = self.client.post(
            "/api/v1/invoices/INV-0001/validate",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "conflict")

        legacy_response = self.client.post(
            "/api/invoices/INV-0001/check",
            headers=self.headers,
        )
        self.assertEqual(legacy_response.status_code, 409)
        self.assertEqual(
            legacy_response.json()["detail"],
            "Released invoices cannot be revalidated.",
        )

        with self.assertRaises(InvoiceStateConflictError):
            repository.save_prebill("INV-0001", {"decision": "flagged"})
        self.assertEqual(repository.get_invoice_review_status("INV-0001"), "released")
        self.assertEqual(
            repository.get_latest_validation("INV-0001")["validation_id"],
            previous_validation["validation_id"],
        )

    def test_concurrent_approval_requests_create_one_record(self) -> None:
        repository = self.app.state.repository
        repository.save_prebill("INV-0001", {"decision": "passed"})
        barrier = threading.Barrier(2)

        def approve() -> str:
            barrier.wait(timeout=5)
            try:
                repository.approve_invoice(
                    "INV-0001",
                    "owner@example.test",
                    "Concurrent approval test",
                )
            except ValueError:
                return "conflict"
            return "approved"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: approve(), range(2)))

        self.assertCountEqual(outcomes, ["approved", "conflict"])
        self.assertEqual(len(repository.list_approvals(invoice_id="INV-0001")), 1)

    def test_schema_migrations_are_idempotent(self) -> None:
        repository = self.app.state.repository
        repository.initialize()
        with repository.connection() as connection:
            versions = connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
            foreign_keys_enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual([row["version"] for row in versions], [1, 2])
        self.assertEqual(foreign_keys_enabled, 1)

    def test_existing_database_is_upgraded_by_migrations(self) -> None:
        path = Path(self.temporary_directory.name) / "legacy.db"
        connection = sqlite3.connect(path)
        try:
            connection.executescript(SCHEMA)
        finally:
            connection.close()

        repository = Repository(path)
        with repository.connection() as connection:
            invoice_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(invoices)").fetchall()
            }
            versions = connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()

        self.assertIn("currency", invoice_columns)
        self.assertEqual([row["version"] for row in versions], [1, 2])

    def test_api_key_required_and_errors_use_versioned_envelope(self) -> None:
        unauthorized = self.client.get("/api/v1/customers")
        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(unauthorized.json()["error"]["code"], "unauthorized")

        missing = self.client.get(
            "/api/v1/customers/UNKNOWN", headers=self.headers
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "not_found")

        invalid = self.client.post(
            "/api/v1/payments",
            headers=self.headers,
            json={"invoice_id": "INV-0001", "amount": "-1"},
        )
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["error"]["code"], "invalid_request")
        self.assertIn("details", invalid.json()["error"])

    def test_api_key_configuration_is_required(self) -> None:
        app_without_key = create_app(
            repository=self.app.state.repository,
            api_key="",
        )
        with TestClient(app_without_key) as client:
            response = client.get("/api/v1/customers")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")

    def test_openapi_documents_versioned_contracts(self) -> None:
        response = self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        paths = response.json()["paths"]
        self.assertIn("/api/v1/payments", paths)
        self.assertIn("/api/v1/collections", paths)
        self.assertIn("/api/v1/invoices/{invoice_id}/validation", paths)
        self.assertIn("patch", paths["/api/v1/collections/{activity_id}"])


if __name__ == "__main__":
    unittest.main()
