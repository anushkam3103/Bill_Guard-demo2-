"""Offline tests for the Document Intelligence cache (no Azure calls)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from document_intelligence.cache import AnalysisCache
from document_intelligence.models import (
    DocumentAnalysisResponse,
    ExtractedDocumentFields,
    ExtractedField,
)

FIELD_NAMES = (
    "certificate_id",
    "po_id",
    "customer_name",
    "customer_id",
    "acceptance_status",
    "acceptance_date",
    "payment_terms",
    "freight_rules",
)


def make_response(blob_name: str = "AC-PO-0001.pdf") -> DocumentAnalysisResponse:
    fields = {name: ExtractedField(status="missing") for name in FIELD_NAMES}
    fields["po_id"] = ExtractedField(
        value="PO-0001", confidence=0.99, evidence="PO ID: PO-0001", status="extracted"
    )
    return DocumentAnalysisResponse(
        document_type="acceptance_certificate",
        blob_name=blob_name,
        status="incomplete",
        fields=ExtractedDocumentFields(**fields),
        overall_confidence=0.99,
        issues=["missing_fields:certificate_id"],
    )


class AnalysisCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_miss_then_hit(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=True)
        pdf = b"%PDF-1.4 same bytes"
        self.assertIsNone(cache.get("a.pdf", "acceptance_certificate", pdf))
        cache.put("a.pdf", "acceptance_certificate", pdf, make_response("a.pdf"))
        hit = cache.get("a.pdf", "acceptance_certificate", pdf)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.fields.po_id.value, "PO-0001")

    def test_changed_pdf_is_a_miss(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=True)
        cache.put("a.pdf", "acceptance_certificate", b"%PDF-1", make_response("a.pdf"))
        self.assertIsNone(cache.get("a.pdf", "acceptance_certificate", b"%PDF-2"))

    def test_document_type_is_part_of_the_key(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=True)
        pdf = b"%PDF-1"
        cache.put("a.pdf", "acceptance_certificate", pdf, make_response("a.pdf"))
        self.assertIsNone(cache.get("a.pdf", "contract", pdf))

    def test_context_is_part_of_the_key(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=True)
        pdf = b"%PDF-1"
        cache.put(
            "a.pdf",
            "acceptance_certificate",
            pdf,
            make_response("a.pdf"),
            context=b"customer mapping v1",
        )
        self.assertIsNone(
            cache.get(
                "a.pdf",
                "acceptance_certificate",
                pdf,
                context=b"customer mapping v2",
            )
        )

    def test_disabled_cache_does_nothing(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=False)
        cache.put("a.pdf", "acceptance_certificate", b"%PDF-1", make_response("a.pdf"))
        self.assertEqual(list(self.dir.iterdir()), [])
        self.assertIsNone(cache.get("a.pdf", "acceptance_certificate", b"%PDF-1"))

    def test_write_failure_is_logged_and_does_not_break_analysis(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=True)
        with patch(
            "document_intelligence.cache.tempfile.NamedTemporaryFile",
            side_effect=OSError("disk unavailable"),
        ):
            with self.assertLogs("document_intelligence.cache", level="WARNING") as logs:
                cache.put(
                    "a.pdf",
                    "acceptance_certificate",
                    b"%PDF-1",
                    make_response("a.pdf"),
                )
        self.assertIn("OSError", logs.output[0])
        self.assertIsNone(cache.get("a.pdf", "acceptance_certificate", b"%PDF-1"))

    def test_corrupt_file_is_treated_as_a_miss(self) -> None:
        cache = AnalysisCache(cache_dir=self.dir, enabled=True)
        pdf = b"%PDF-1"
        cache.put("a.pdf", "acceptance_certificate", pdf, make_response("a.pdf"))
        (saved,) = self.dir.glob("*.json")
        saved.write_text("{ not valid json", encoding="utf-8")
        self.assertIsNone(cache.get("a.pdf", "acceptance_certificate", pdf))


if __name__ == "__main__":
    unittest.main()
