"""Opt-in live Azure integration tests for uploaded acceptance certificates."""

from __future__ import annotations

import csv
import os
import unittest

from document_intelligence.config import AzureSettings
from document_intelligence.extraction import (
    CUSTOMER_CSV_PATH,
    AzureDocumentExtractor,
    _load_customer_ids_by_name,
    _normalize_customer_name,
)


class CustomerCsvPathTests(unittest.TestCase):
    def test_customer_csv_is_loaded_from_the_project_root(self) -> None:
        self.assertTrue(CUSTOMER_CSV_PATH.is_file())
        self.assertTrue(_load_customer_ids_by_name())


@unittest.skipUnless(
    os.getenv("RUN_AZURE_INTEGRATION_TESTS") == "1",
    "Set RUN_AZURE_INTEGRATION_TESTS=1 to run billable live Azure tests.",
)
class AzureAcceptanceCertificateIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.extractor = AzureDocumentExtractor(AzureSettings.from_environment())
        cls.customer_ids_by_name: dict[str, set[str]] = {}
        with CUSTOMER_CSV_PATH.open(encoding="utf-8-sig", newline="") as customer_file:
            for row in csv.DictReader(customer_file):
                key = _normalize_customer_name(row["customer_name"])
                cls.customer_ids_by_name.setdefault(key, set()).add(row["customer_id"])

    @classmethod
    def tearDownClass(cls) -> None:
        cls.extractor.close()

    def assert_live_certificate_is_resolved_and_accepted(self, blob_name: str) -> None:
        response = self.extractor.analyze(blob_name, "acceptance_certificate")
        fields = response.fields

        self.assertEqual(response.status, "complete")
        self.assertEqual(fields.customer_name.status, "extracted")
        self.assertTrue(fields.customer_name.value)
        self.assertTrue(fields.customer_name.evidence.startswith("Customer:"))

        expected_customer_ids = self.customer_ids_by_name[
            _normalize_customer_name(fields.customer_name.value)
        ]
        self.assertEqual(len(expected_customer_ids), 1)
        self.assertEqual(fields.customer_id.value, next(iter(expected_customer_ids)))
        self.assertEqual(fields.customer_id.status, "extracted")
        self.assertEqual(
            fields.customer_id.source,
            "data_improved/customers.csv exact customer_name match",
        )
        self.assertEqual(fields.customer_id.evidence, fields.customer_name.evidence)

        self.assertEqual(fields.acceptance_status.value, "Accepted")
        self.assertEqual(fields.acceptance_status.status, "extracted")
        self.assertIn("Accepted items:", fields.acceptance_status.evidence)
        self.assertIn("Authorized Signatory", fields.acceptance_status.evidence)

    def test_ac_po_0001_uses_live_azure_extraction(self) -> None:
        self.assert_live_certificate_is_resolved_and_accepted("AC-PO-0001.pdf")

    def test_ac_po_0002_uses_live_azure_extraction(self) -> None:
        self.assert_live_certificate_is_resolved_and_accepted("AC-PO-0002.pdf")


if __name__ == "__main__":
    unittest.main()
