"""Azure Blob retrieval and Azure AI Document Intelligence extraction."""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import mean
from typing import Any, Pattern

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient

from document_intelligence.config import AzureSettings
from document_intelligence.models import (
    DocumentAnalysisResponse,
    DocumentType,
    ExtractedDocumentFields,
    ExtractedField,
    FieldStatus,
)


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float | None


CERTIFICATE_FIELD_PATTERNS: dict[str, Pattern[str]] = {
    "certificate_id": re.compile(
        r"\bcertificate\s*(?:id|no\.?|number)\s*[:=#]\s*([A-Z0-9][A-Z0-9/-]*)",
        re.IGNORECASE,
    ),
    "po_id": re.compile(
        r"\b(?:purchase\s+order|po)\s*(?:(?:id|no\.?|number)\s*)?[:=#]\s*(PO-[A-Z0-9-]+)",
        re.IGNORECASE,
    ),
    "customer_name": re.compile(
        r"^\s*customer\s*:\s*(.*?)\s*$",
        re.IGNORECASE,
    ),
    "acceptance_date": re.compile(
        r"\b(?:acceptance\s+date|accepted\s+on)\s*[:=]\s*(\d{4}-\d{2}-\d{2})\b",
        re.IGNORECASE,
    ),
}
ACCEPTANCE_STATUS_PATTERN = re.compile(
    r"^\s*(?:(?:acceptance\s+)?status\s*[:=]\s*)?"
    r"(accepted|rejected|pending)\s*[.!]?\s*$",
    re.IGNORECASE,
)
CLEAR_ACCEPTANCE_WORDING_PATTERN = re.compile(
    r"\b(?:goods|items|shipment|delivery)\s+"
    r"(?:(?:are|were|is|was|have\s+been|has\s+been)\s+)?accepted\b"
    r"|\baccepted\s+(?:in\s+full|without\s+reservation)\b",
    re.IGNORECASE,
)
CLEAR_REJECTION_WORDING_PATTERN = re.compile(
    r"\b(?:goods|items|shipment|delivery)\s+"
    r"(?:(?:are|were|is|was|have\s+been|has\s+been)\s+)?rejected\b"
    r"|\b(?:goods|items|shipment|delivery)\s+"
    r"(?:have|has)\s+not\s+been\s+accepted\b"
    r"|\b(?:goods|items|shipment|delivery)\s+(?:are|were|is|was)\s+not\s+accepted\b",
    re.IGNORECASE,
)
ACCEPTED_ITEMS_HEADER_PATTERN = re.compile(r"^\s*accepted\s+items\s*:\s*$", re.IGNORECASE)
SIGNOFF_HEADER_PATTERN = re.compile(
    r"^\s*(?:synthetic\s+)?sign[- ]off\s*:\s*$",
    re.IGNORECASE,
)
AUTHORIZED_SIGNATORY_PATTERN = re.compile(
    r"^\s*(?:.+?\s*[-,]\s*authorized\s+(?:signatory|signer)"
    r"|authorized\s+(?:signatory|signer)\s*[:=]\s*.+?)\s*$",
    re.IGNORECASE,
)
CONTRACT_FIELD_PATTERNS: dict[str, Pattern[str]] = {
    "payment_terms": re.compile(
        r"\bpayment\s+terms?\s*[:=]\s*(.+?)\s*$",
        re.IGNORECASE,
    ),
    "freight_rules": re.compile(
        r"\bfreight(?:\s+(?:rule|terms?))?\s*[:=]\s*(.+?)\s*$",
        re.IGNORECASE,
    ),
}
ALL_FIELD_NAMES = (
    "certificate_id",
    "po_id",
    "customer_name",
    "customer_id",
    "acceptance_status",
    "acceptance_date",
    "payment_terms",
    "freight_rules",
)
FIELDS_BY_DOCUMENT_TYPE: dict[DocumentType, tuple[str, ...]] = {
    "acceptance_certificate": (
        "certificate_id",
        "po_id",
        "customer_name",
        "customer_id",
        "acceptance_status",
        "acceptance_date",
    ),
    "contract": ("payment_terms", "freight_rules"),
}
CUSTOMER_CSV_PATH = (
    Path(__file__).resolve().parents[2] / "data_improved" / "customers.csv"
)


def _spans(item: Any) -> list[tuple[int, int]]:
    spans = getattr(item, "spans", None) or []
    return [
        (int(span.offset), int(span.offset) + int(span.length))
        for span in spans
        if getattr(span, "offset", None) is not None
        and getattr(span, "length", None) is not None
    ]


def _confidence_for_line(line: Any, words: list[Any]) -> float | None:
    """Average confidence for OCR words whose character spans overlap this line."""
    line_spans = _spans(line)
    if not line_spans:
        return None
    confidences: list[float] = []
    for word in words:
        confidence = getattr(word, "confidence", None)
        if confidence is None:
            continue
        if any(
            word_start < line_end and line_start < word_end
            for line_start, line_end in line_spans
            for word_start, word_end in _spans(word)
        ):
            confidences.append(float(confidence))
    return round(mean(confidences), 4) if confidences else None


def _ocr_lines(result: Any) -> list[OcrLine]:
    extracted: list[OcrLine] = []
    for page in getattr(result, "pages", None) or []:
        words = getattr(page, "words", None) or []
        for line in getattr(page, "lines", None) or []:
            content = getattr(line, "content", None)
            if content and content.strip():
                extracted.append(
                    OcrLine(
                        text=content.strip(),
                        confidence=_confidence_for_line(line, words),
                    )
                )
    if extracted:
        return extracted
    # Some responses expose document text without page-level line objects.
    content = getattr(result, "content", None)
    if isinstance(content, str):
        return [OcrLine(text=line.strip(), confidence=None) for line in content.splitlines() if line.strip()]
    return []


def _empty_fields(
    document_type: DocumentType, status: FieldStatus
) -> ExtractedDocumentFields:
    relevant = set(FIELDS_BY_DOCUMENT_TYPE[document_type])
    return ExtractedDocumentFields(
        **{
            name: ExtractedField(
                value=None,
                confidence=None,
                evidence=None,
                status=status if name in relevant else "not_applicable",
            )
            for name in ALL_FIELD_NAMES
        }
    )


def _extract_field(
    lines: list[OcrLine],
    pattern: Pattern[str],
    field_name: str,
) -> tuple[ExtractedField, str | None]:
    matches: list[tuple[str, OcrLine]] = []
    for line in lines:
        match = pattern.search(line.text)
        if match:
            matches.append((match.group(1).strip(), line))
    distinct_values = {value for value, _ in matches}
    if not matches:
        return ExtractedField(status="missing"), None
    if len(distinct_values) > 1:
        # Preserve conflicting evidence instead of selecting an arbitrary value.
        evidence = " | ".join(line.text for _, line in matches)
        return (
            ExtractedField(
                evidence=evidence,
                status="unreadable",
            ),
            f"ambiguous_{field_name}",
        )
    value, evidence_line = matches[0]
    if not value:
        return (
            ExtractedField(
                confidence=evidence_line.confidence,
                evidence=evidence_line.text,
                source="azure_ai_document_intelligence",
                status="unreadable",
            ),
            f"empty_{field_name}",
        )
    if field_name == "acceptance_status":
        value = value.capitalize()
    if field_name == "acceptance_date":
        try:
            value = date.fromisoformat(value).isoformat()
        except ValueError:
            return (
                ExtractedField(
                    confidence=evidence_line.confidence,
                    evidence=evidence_line.text,
                    status="unreadable",
                ),
                "invalid_acceptance_date",
            )
    return (
        ExtractedField(
            value=value,
            confidence=evidence_line.confidence,
            evidence=evidence_line.text,
            source="azure_ai_document_intelligence",
            status="extracted",
        ),
        None,
    )


def _normalize_customer_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join(normalized.casefold().split())


def _load_customer_ids_by_name() -> dict[str, set[str]]:
    with CUSTOMER_CSV_PATH.open(encoding="utf-8-sig", newline="") as customer_file:
        reader = csv.DictReader(customer_file)
        required_columns = {"customer_id", "customer_name"}
        if reader.fieldnames is None or not required_columns.issubset(reader.fieldnames):
            raise ValueError(
                f"{CUSTOMER_CSV_PATH} must contain customer_id and customer_name columns."
            )
        customer_ids_by_name: dict[str, set[str]] = {}
        for row_number, row in enumerate(reader, start=2):
            customer_id = (row.get("customer_id") or "").strip()
            customer_name = (row.get("customer_name") or "").strip()
            if not customer_id or not customer_name:
                raise ValueError(
                    f"{CUSTOMER_CSV_PATH} has an empty customer ID or name on row {row_number}."
                )
            key = _normalize_customer_name(customer_name)
            customer_ids_by_name.setdefault(key, set()).add(customer_id)
    return customer_ids_by_name


def _resolve_customer_id(
    customer_name: ExtractedField,
    customer_ids_by_name: dict[str, set[str]],
) -> tuple[ExtractedField, str | None]:
    source = "data_improved/customers.csv exact customer_name match"
    if customer_name.status != "extracted" or not customer_name.value:
        return (
            ExtractedField(
                evidence=customer_name.evidence,
                source=source,
                status=customer_name.status,
            ),
            None,
        )
    matching_ids = customer_ids_by_name.get(
        _normalize_customer_name(customer_name.value),
        set(),
    )
    # Resolve only a unique normalized exact match; never guess between customers.
    if len(matching_ids) == 1:
        return (
            ExtractedField(
                value=next(iter(matching_ids)),
                evidence=customer_name.evidence,
                source=source,
                status="extracted",
            ),
            None,
        )
    if not matching_ids:
        return (
            ExtractedField(
                evidence=customer_name.evidence,
                source=source,
                status="missing",
            ),
            "customer_id_not_found_in_customers_csv",
        )
    return (
        ExtractedField(
            evidence=customer_name.evidence,
            source=source,
            status="unreadable",
        ),
        "ambiguous_customer_name_in_customers_csv",
    )


def _accepted_items_signoff_evidence(lines: list[OcrLine]) -> list[OcrLine] | None:
    for header_index, header_line in enumerate(lines):
        if not ACCEPTED_ITEMS_HEADER_PATTERN.fullmatch(header_line.text):
            continue
        signoff_index = next(
            (
                index
                for index in range(header_index + 1, len(lines))
                if SIGNOFF_HEADER_PATTERN.fullmatch(lines[index].text)
            ),
            None,
        )
        if signoff_index is None:
            continue
        item_lines = [
            line
            for line in lines[header_index + 1 : signoff_index]
            if line.text.strip()
        ]
        if not item_lines:
            continue
        signatory_line = next(
            (
                line
                for line in lines[signoff_index + 1 : signoff_index + 3]
                if AUTHORIZED_SIGNATORY_PATTERN.fullmatch(line.text)
            ),
            None,
        )
        if signatory_line is not None:
            return [header_line, *item_lines, lines[signoff_index], signatory_line]
    return None


def _extract_acceptance_status(
    lines: list[OcrLine],
) -> tuple[ExtractedField, str | None]:
    outcomes: dict[str, list[OcrLine]] = {}
    for line in lines:
        status_match = ACCEPTANCE_STATUS_PATTERN.fullmatch(line.text)
        if status_match:
            outcome = status_match.group(1).capitalize()
            outcomes.setdefault(outcome, []).append(line)
        elif CLEAR_ACCEPTANCE_WORDING_PATTERN.search(line.text):
            outcomes.setdefault("Accepted", []).append(line)
        elif CLEAR_REJECTION_WORDING_PATTERN.search(line.text):
            outcomes.setdefault("Rejected", []).append(line)

    section_evidence = _accepted_items_signoff_evidence(lines)
    if section_evidence:
        outcomes.setdefault("Accepted", []).extend(section_evidence)

    if not outcomes:
        return (
            ExtractedField(
                status="missing",
                source="azure_ai_document_intelligence",
            ),
            "acceptance_status_requires_review",
        )
    if len(outcomes) > 1:
        evidence_lines = [
            line.text
            for outcome_lines in outcomes.values()
            for line in outcome_lines
        ]
        return (
            ExtractedField(
                evidence="\n".join(dict.fromkeys(evidence_lines)),
                source="azure_ai_document_intelligence",
                status="unreadable",
            ),
            "conflicting_acceptance_status_evidence",
        )

    outcome, evidence_lines = next(iter(outcomes.items()))
    unique_evidence = list(dict.fromkeys(evidence_lines))
    confidence_values = [
        line.confidence for line in unique_evidence if line.confidence is not None
    ]
    return (
        ExtractedField(
            value=outcome,
            confidence=round(mean(confidence_values), 4) if confidence_values else None,
            evidence="\n".join(line.text for line in unique_evidence),
            source="azure_ai_document_intelligence",
            status="extracted",
        ),
        None,
    )


class AzureDocumentExtractor:
    """Analyze PDFs stored in Blob Storage using Azure AI Document Intelligence."""

    model_id = "prebuilt-layout"

    def __init__(self, settings: AzureSettings) -> None:
        self._settings = settings
        self._blob_service = BlobServiceClient.from_connection_string(
            settings.storage_connection_string
        )
        self._document_client = DocumentIntelligenceClient(
            endpoint=settings.document_intelligence_endpoint,
            credential=AzureKeyCredential(settings.document_intelligence_key),
        )

    def close(self) -> None:
        self._document_client.close()
        self._blob_service.close()

    def analyze(
        self, blob_name: str, document_type: DocumentType
    ) -> DocumentAnalysisResponse:
        blob_client = self._blob_service.get_blob_client(
            container=self._settings.storage_container,
            blob=blob_name,
        )
        try:
            pdf_bytes = blob_client.download_blob().readall()
        except ResourceNotFoundError:
            return DocumentAnalysisResponse(
                document_type=document_type,
                blob_name=blob_name,
                status="missing",
                fields=_empty_fields(document_type, "missing"),
                issues=["blob_or_container_not_found"],
            )
        if not pdf_bytes:
            return self._unreadable(blob_name, document_type, "empty_document")
        if not pdf_bytes.startswith(b"%PDF-"):
            return self._unreadable(blob_name, document_type, "not_a_pdf")

        try:
            poller = self._document_client.begin_analyze_document(
                self.model_id,
                body=pdf_bytes,
                content_type="application/pdf",
            )
            result = poller.result()
        except HttpResponseError as error:
            # Treat unsupported/bad documents as unreadable; let service failures surface.
            if error.status_code in (400, 415, 422):
                return self._unreadable(
                    blob_name,
                    document_type,
                    "document_intelligence_rejected_document",
                )
            raise

        lines = _ocr_lines(result)
        if not lines:
            return self._unreadable(blob_name, document_type, "no_readable_text")

        patterns = (
            CERTIFICATE_FIELD_PATTERNS
            if document_type == "acceptance_certificate"
            else CONTRACT_FIELD_PATTERNS
        )
        fields: dict[str, ExtractedField] = {
            name: ExtractedField(status="not_applicable")
            for name in ALL_FIELD_NAMES
        }
        issues: list[str] = []
        for field_name in FIELDS_BY_DOCUMENT_TYPE[document_type]:
            if field_name == "customer_id":
                continue
            if field_name == "acceptance_status":
                extracted, issue = _extract_acceptance_status(lines)
                fields[field_name] = extracted
                if issue:
                    issues.append(issue)
                continue
            extracted, issue = _extract_field(
                lines,
                patterns[field_name],
                field_name,
            )
            fields[field_name] = extracted
            if issue:
                issues.append(issue)

        if document_type == "acceptance_certificate":
            customer_ids_by_name = _load_customer_ids_by_name()
            customer_id, issue = _resolve_customer_id(
                fields["customer_name"],
                customer_ids_by_name,
            )
            fields["customer_id"] = customer_id
            if issue:
                issues.append(issue)

        missing_fields = [
            name
            for name in FIELDS_BY_DOCUMENT_TYPE[document_type]
            if fields[name].status == "missing"
        ]
        unreadable_fields = [
            name
            for name in FIELDS_BY_DOCUMENT_TYPE[document_type]
            if fields[name].status == "unreadable"
        ]
        if missing_fields:
            issues.append("missing_fields:" + ",".join(missing_fields))
        if unreadable_fields:
            issues.append("unreadable_fields:" + ",".join(unreadable_fields))
        relevant_confidences: list[float] = []
        for name in FIELDS_BY_DOCUMENT_TYPE[document_type]:
            field = fields[name]
            if field.status == "extracted" and field.confidence is not None:
                relevant_confidences.append(field.confidence)
        overall_confidence = (
            round(mean(relevant_confidences), 4) if relevant_confidences else None
        )
        status = (
            "complete"
            if all(
                fields[name].status == "extracted"
                for name in FIELDS_BY_DOCUMENT_TYPE[document_type]
            )
            else "incomplete"
        )
        return DocumentAnalysisResponse(
            document_type=document_type,
            blob_name=blob_name,
            status=status,
            fields=ExtractedDocumentFields(**fields),
            overall_confidence=overall_confidence,
            issues=issues,
        )

    @staticmethod
    def _unreadable(
        blob_name: str, document_type: DocumentType, issue: str
    ) -> DocumentAnalysisResponse:
        return DocumentAnalysisResponse(
            document_type=document_type,
            blob_name=blob_name,
            status="unreadable",
            fields=_empty_fields(document_type, "unreadable"),
            issues=[issue],
        )
