"""Offline integration tests for the extractor and its disk cache."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from document_intelligence.cache import AnalysisCache
from document_intelligence.config import AzureSettings
from document_intelligence.extraction import AzureDocumentExtractor


class AnalysisCacheExtractorIntegrationTests(unittest.TestCase):
    def test_reuses_cached_extraction_without_calling_azure_again(self) -> None:
        pdf_bytes = b"%PDF-1.4 test document"
        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = AnalysisCache(cache_dir=Path(temporary_directory), enabled=True)
            blob_client = Mock()
            blob_client.download_blob.return_value.readall.return_value = pdf_bytes
            blob_service = Mock()
            blob_service.get_blob_client.return_value = blob_client

            poller = Mock()
            poller.result.return_value = SimpleNamespace(
                content="Payment Terms: Net 30\nFreight: FOB"
            )
            document_client = Mock()
            document_client.begin_analyze_document.return_value = poller

            settings = AzureSettings(
                document_intelligence_endpoint="https://example.test",
                document_intelligence_key="test-key",
                storage_connection_string="test-connection",
                storage_container="test-container",
            )
            with (
                patch(
                    "document_intelligence.extraction.AnalysisCache",
                    return_value=cache,
                ),
                patch(
                    "document_intelligence.extraction.BlobServiceClient"
                ) as blob_service_client,
                patch(
                    "document_intelligence.extraction.DocumentIntelligenceClient",
                    return_value=document_client,
                ),
            ):
                blob_service_client.from_connection_string.return_value = blob_service
                extractor = AzureDocumentExtractor(settings)
                self.addCleanup(extractor.close)

                first = extractor.analyze("contract.pdf", "contract")
                second = extractor.analyze("contract.pdf", "contract")

            self.assertEqual(first.status, "complete")
            self.assertEqual(first.fields.payment_terms.value, "Net 30")
            self.assertEqual(first.fields.freight_rules.value, "FOB")
            self.assertEqual(second, first)
            document_client.begin_analyze_document.assert_called_once_with(
                "prebuilt-layout",
                body=pdf_bytes,
                content_type="application/pdf",
            )
            self.assertEqual(blob_client.download_blob.call_count, 2)

    def test_customer_mapping_change_invalidates_cached_certificate(self) -> None:
        pdf_bytes = b"%PDF-1.4 test certificate"
        csv_versions = [
            b"customer_id,customer_name\nC-1,Acme Ltd\n",
            b"customer_id,customer_name\nC-2,Acme Ltd\n",
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = AnalysisCache(cache_dir=Path(temporary_directory), enabled=True)
            blob_client = Mock()
            blob_client.download_blob.return_value.readall.return_value = pdf_bytes
            blob_service = Mock()
            blob_service.get_blob_client.return_value = blob_client

            poller = Mock()
            poller.result.return_value = SimpleNamespace(
                content=(
                    "Certificate ID: CERT-1\n"
                    "PO ID: PO-1\n"
                    "Customer: Acme Ltd\n"
                    "Acceptance Date: 2026-01-01\n"
                    "Accepted"
                )
            )
            document_client = Mock()
            document_client.begin_analyze_document.return_value = poller
            settings = AzureSettings(
                document_intelligence_endpoint="https://example.test",
                document_intelligence_key="test-key",
                storage_connection_string="test-connection",
                storage_container="test-container",
            )

            with (
                patch(
                    "document_intelligence.extraction.AnalysisCache",
                    return_value=cache,
                ),
                patch(
                    "document_intelligence.extraction.CUSTOMER_CSV_PATH"
                ) as customer_csv_path,
                patch(
                    "document_intelligence.extraction.BlobServiceClient"
                ) as blob_service_client,
                patch(
                    "document_intelligence.extraction.DocumentIntelligenceClient",
                    return_value=document_client,
                ),
            ):
                customer_csv_path.read_bytes.side_effect = csv_versions
                blob_service_client.from_connection_string.return_value = blob_service
                extractor = AzureDocumentExtractor(settings)
                self.addCleanup(extractor.close)

                first = extractor.analyze("certificate.pdf", "acceptance_certificate")
                second = extractor.analyze("certificate.pdf", "acceptance_certificate")

            self.assertEqual(first.fields.customer_id.value, "C-1")
            self.assertEqual(second.fields.customer_id.value, "C-2")
            self.assertEqual(document_client.begin_analyze_document.call_count, 2)


if __name__ == "__main__":
    unittest.main()
