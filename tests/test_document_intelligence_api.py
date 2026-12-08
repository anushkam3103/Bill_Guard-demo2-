"""API tests that do not fake Azure extraction or call Azure services."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from document_intelligence.api import app


class DocumentIntelligenceApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_health_is_a_local_liveness_check(self) -> None:
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_rejects_unknown_document_type_before_azure_configuration(self) -> None:
        response = self.client.post(
            "/documents/analyze",
            json={"blob_name": "certificates/sample.pdf", "document_type": "invoice"},
        )

        self.assertEqual(response.status_code, 422)

    def test_reports_missing_azure_configuration_without_extraction(self) -> None:
        empty_azure_environment = {
            "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT": "",
            "AZURE_DOCUMENT_INTELLIGENCE_KEY": "",
            "AZURE_STORAGE_CONNECTION_STRING": "",
            "AZURE_STORAGE_CONTAINER": "",
        }
        with patch.dict(os.environ, empty_azure_environment):
            response = self.client.post(
                "/documents/analyze",
                json={
                    "blob_name": "certificates/sample.pdf",
                    "document_type": "acceptance_certificate",
                },
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT", response.json()["detail"])

    def test_test_extraction_endpoint_uses_the_same_configuration_guard(self) -> None:
        empty_azure_environment = {
            "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT": "",
            "AZURE_DOCUMENT_INTELLIGENCE_KEY": "",
            "AZURE_STORAGE_CONNECTION_STRING": "",
            "AZURE_STORAGE_CONTAINER": "",
        }
        with patch.dict(os.environ, empty_azure_environment):
            response = self.client.post(
                "/documents/test-extraction",
                json={
                    "blob_name": "sample.pdf",
                    "document_type": "acceptance_certificate",
                },
            )

        self.assertEqual(response.status_code, 503)

    def test_rejects_non_relative_blob_name(self) -> None:
        response = self.client.post(
            "/documents/analyze",
            json={
                "blob_name": "../outside/sample.pdf",
                "document_type": "contract",
            },
        )

        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
