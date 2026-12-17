"""Read PDFs from Azure Blob Storage and pull out their key fields.

The big picture, in plain words:

1. A PDF (for example an acceptance certificate) sits in a Blob Storage container.
2. We download it and send it to Azure AI Document Intelligence, which "reads"
   the page (OCR) and gives back the text line by line.
3. We look through those lines for labels such as "PO ID:" or "Acceptance Date:"
   using regular expressions, and collect the values.
4. For every field we report the value, how confident Azure was, the exact line
   we found it on (the evidence), and a status: extracted, missing or unreadable.

We never guess. If a label is not on the page, the field is marked "missing".
If the page says two different things, the field is marked "unreadable" so a
human can review it.

Results are cached on disk (see cache.py) so the same PDF is never paid for twice.
"""

from __future__ import annotations

import csv
import io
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

from document_intelligence.cache import AnalysisCache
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
    """One line of text that Azure read from the page.

    confidence is a number from 0 to 1 (1 = Azure is very sure it read the
    line correctly). It is None when Azure did not give us one.
    """

    text: str
    confidence: float | None


# ---------------------------------------------------------------------------
# Patterns: how we recognise each field in the text Azure gives us.
# Each pattern has ONE bracketed group "( ... )" that captures the value.
# Matching ignores upper/lower case.
# ---------------------------------------------------------------------------

# Fields found on an acceptance certificate, e.g. "PO ID: PO-0001".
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
# A line that is only a status word, e.g. "Accepted" or "Status: Rejected".
ACCEPTANCE_STATUS_PATTERN = re.compile(
    r"^\s*(?:(?:acceptance\s+)?status\s*[:=]\s*)?"
    r"(accepted|rejected|pending)\s*[.!]?\s*$",
    re.IGNORECASE,
)
# Sentences that clearly say the goods were accepted, e.g. "Goods are accepted".
CLEAR_ACCEPTANCE_WORDING_PATTERN = re.compile(
    r"\b(?:goods|items|shipment|delivery)\s+"
    r"(?:(?:are|were|is|was|have\s+been|has\s+been)\s+)?accepted\b"
    r"|\baccepted\s+(?:in\s+full|without\s+reservation)\b",
    re.IGNORECASE,
)
# Sentences that clearly say the goods were rejected or NOT accepted.
CLEAR_REJECTION_WORDING_PATTERN = re.compile(
    r"\b(?:goods|items|shipment|delivery)\s+"
    r"(?:(?:are|were|is|was|have\s+been|has\s+been)\s+)?rejected\b"
    r"|\b(?:goods|items|shipment|delivery)\s+"
    r"(?:have|has)\s+not\s+been\s+accepted\b"
    r"|\b(?:goods|items|shipment|delivery)\s+(?:are|were|is|was)\s+not\s+accepted\b",
    re.IGNORECASE,
)
# The three pieces of an "Accepted items" section: the heading, the sign-off
# heading, and the authorized signatory line. Together they count as proof of
# acceptance (see _accepted_items_signoff_evidence).
ACCEPTED_ITEMS_HEADER_PATTERN = re.compile(
    r"^\s*accepted\s+items\s*:\s*$",
    re.IGNORECASE,
)
SIGNOFF_HEADER_PATTERN = re.compile(
    r"^\s*(?:synthetic\s+)?sign[- ]off\s*:\s*$",
    re.IGNORECASE,
)
AUTHORIZED_SIGNATORY_PATTERN = re.compile(
    r"^\s*(?:.+?\s*[-,]\s*authorized\s+(?:signatory|signer)"
    r"|authorized\s+(?:signatory|signer)\s*[:=]\s*.+?)\s*$",
    re.IGNORECASE,
)
# Fields found on a contract, e.g. "Payment Terms: Net 30".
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
# Every field the API can return. Fields that do not apply to a document type
# are reported with the status "not_applicable".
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
# Which fields we actually look for, per document type.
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
# Customer list used to turn a customer NAME from the PDF into a customer ID.
CUSTOMER_CSV_PATH = (
    Path(__file__).resolve().parents[2] / "data_improved" / "customers.csv"
)


def _spans(item: Any) -> list[tuple[int, int]]:
    """Return where an item sits in Azure's full text, as (start, end) pairs.

    Azure describes the position of every line and word as an offset (where it
    starts) and a length. We turn that into (start, end) so we can later check
    which words belong to which line.
    """
    spans = getattr(item, "spans", None) or []
    return [
        (int(span.offset), int(span.offset) + int(span.length))
        for span in spans
        if getattr(span, "offset", None) is not None
        and getattr(span, "length", None) is not None
    ]


def _confidence_for_line(line: Any, words: list[Any]) -> float | None:
    """Work out how sure Azure is about a whole line.

    Azure scores individual words, not lines. So we find the words that overlap
    this line's position and average their scores. Returns None if there is
    nothing to average.
    """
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
    """Turn Azure's answer into a simple list of text lines.

    Normally we read the lines page by page. If Azure gave no per-page lines,
    we fall back to splitting its plain text answer. Empty list = nothing readable.
    """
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
    # Fallback: no page lines, so split the plain text (no confidence available).
    content = getattr(result, "content", None)
    if isinstance(content, str):
        return [
            OcrLine(text=line.strip(), confidence=None)
            for line in content.splitlines()
            if line.strip()
        ]
    return []


def _empty_fields(
    document_type: DocumentType, status: FieldStatus
) -> ExtractedDocumentFields:
    """Build a full set of blank fields, all marked with the same status.

    Used when the whole document failed (not found, not a PDF, unreadable).
    Fields that do not belong to this document type say "not_applicable".
    """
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
    """Find one field's value in the page lines.

    Returns the field plus an optional issue code for the reviewer:
      * no line matches            -> status "missing"
      * lines disagree             -> status "unreadable" (ambiguous)
      * label present, value empty -> status "unreadable" (empty)
      * exactly one clear value    -> status "extracted"
    """
    # Collect every line that matches this field's pattern.
    matches: list[tuple[str, OcrLine]] = []
    for line in lines:
        match = pattern.search(line.text)
        if match:
            matches.append((match.group(1).strip(), line))
    distinct_values = {value for value, _ in matches}
    if not matches:
        return ExtractedField(status="missing"), None
    if len(distinct_values) > 1:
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
    # Tidy the value into one standard form.
    if field_name == "acceptance_status":
        value = value.capitalize()
    if field_name == "acceptance_date":
        # Accept only real calendar dates, written as YYYY-MM-DD.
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
    """Make a customer name safe to compare.

    Ignores upper/lower case, fancy unicode look-alike characters and extra
    spaces, so "ACME  Ltd" and "Acme Ltd" count as the same name.
    """
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join(normalized.casefold().split())


def _load_customer_ids_by_name(csv_bytes: bytes | None = None) -> dict[str, set[str]]:
    """Read customers.csv into {normalized name: {customer ids}}.

    A name maps to a SET of ids because two customers could share a name; the
    caller treats that as ambiguous instead of picking one.
    """
    if csv_bytes is None:
        csv_bytes = CUSTOMER_CSV_PATH.read_bytes()
    customer_file = io.StringIO(csv_bytes.decode("utf-8-sig"), newline="")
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
    """Find the customer ID that belongs to the customer name from the PDF.

    The PDF only shows a name. We look that exact name up in customers.csv:
      * exactly one id  -> extracted
      * no id           -> missing (name not in the CSV)
      * more than one   -> unreadable (ambiguous, a human must decide)
    """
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
    """Look for a signed "Accepted items" section and return its lines.

    A valid section has, in order: an "Accepted items:" heading, at least one
    item, a "Sign-off:" heading, and an "Authorized Signatory" line right after.
    Returns those lines as evidence, or None if no complete section exists.
    """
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
    """Decide whether the goods were Accepted, Rejected or Pending.

    We gather every piece of evidence on the page, grouped by outcome. Then:
      * no evidence              -> missing (needs review)
      * evidence for 2+ outcomes -> unreadable (the page contradicts itself)
      * evidence for one outcome -> extracted
    """
    # outcome name ("Accepted", ...) -> the lines that support it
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

    # A signed "Accepted items" section also counts as proof of acceptance.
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

    # Exactly one outcome: report it, removing repeated evidence lines.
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
    """Download a PDF from Blob Storage and extract its fields.

    Create one per request and call close() when finished (the API does this).
    """

    # Azure's ready-made "layout" model: it reads all the text on the page.
    # No custom training needed.
    model_id = "prebuilt-layout"

    def __init__(self, settings: AzureSettings) -> None:
        self._settings = settings
        self._cache = AnalysisCache()
        self._blob_service = BlobServiceClient.from_connection_string(
            settings.storage_connection_string
        )
        self._document_client = DocumentIntelligenceClient(
            endpoint=settings.document_intelligence_endpoint,
            credential=AzureKeyCredential(settings.document_intelligence_key),
        )

    def close(self) -> None:
        """Release the connections to Azure."""
        self._document_client.close()
        self._blob_service.close()

    def analyze(
        self, blob_name: str, document_type: DocumentType
    ) -> DocumentAnalysisResponse:
        """Analyze one PDF and return its extracted fields.

        Steps:
          1. Download the PDF from Blob Storage.
          2. Reject it early if it is missing, empty or not a real PDF.
          3. Reuse the saved result if we analyzed this exact PDF before.
          4. Otherwise ask Azure to read it (this step costs money).
          5. Pull the fields out of the text, then save the result.
        """
        # Step 1: download the PDF.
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
        # Step 2: cheap sanity checks before we spend money on Azure.
        if not pdf_bytes:
            return self._unreadable(blob_name, document_type, "empty_document")
        if not pdf_bytes.startswith(b"%PDF-"):
            return self._unreadable(blob_name, document_type, "not_a_pdf")

        customer_csv_bytes = (
            CUSTOMER_CSV_PATH.read_bytes()
            if document_type == "acceptance_certificate"
            else b""
        )

        # Step 3: free answer if we have seen this exact PDF before.
        cached = self._cache.get(
            blob_name,
            document_type,
            pdf_bytes,
            context=customer_csv_bytes,
        )
        if cached is not None:
            return cached

        # Step 4: send the PDF to Azure and wait for it to finish reading.
        try:
            poller = self._document_client.begin_analyze_document(
                self.model_id,
                body=pdf_bytes,
                content_type="application/pdf",
            )
            result = poller.result()
        except HttpResponseError as error:
            # 400/415/422 mean Azure refused this particular document, so we
            # report it as unreadable. Anything else (e.g. wrong key, no
            # network) is a real failure and is raised to the API layer.
            if error.status_code in (400, 415, 422):
                return self._unreadable(
                    blob_name,
                    document_type,
                    "document_intelligence_rejected_document",
                )
            raise

        # Step 5: turn Azure's answer into lines of text and search them.
        lines = _ocr_lines(result)
        if not lines:
            return self._unreadable(blob_name, document_type, "no_readable_text")

        # Pick the pattern set that matches this kind of document.
        patterns = (
            CERTIFICATE_FIELD_PATTERNS
            if document_type == "acceptance_certificate"
            else CONTRACT_FIELD_PATTERNS
        )
        # Start with every field "not_applicable", then fill in the relevant ones.
        fields: dict[str, ExtractedField] = {
            name: ExtractedField(status="not_applicable")
            for name in ALL_FIELD_NAMES
        }
        issues: list[str] = []
        for field_name in FIELDS_BY_DOCUMENT_TYPE[document_type]:
            if field_name == "customer_id":
                continue  # not printed on the PDF; looked up from the CSV below
            if field_name == "acceptance_status":
                # Status needs its own logic (it may be spread over several lines).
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

        # The customer ID is not on the PDF, so look it up by customer name.
        if document_type == "acceptance_certificate":
            customer_ids_by_name = _load_customer_ids_by_name(customer_csv_bytes)
            customer_id, issue = _resolve_customer_id(
                fields["customer_name"],
                customer_ids_by_name,
            )
            fields["customer_id"] = customer_id
            if issue:
                issues.append(issue)

        # Summarise problems: which fields were missing or unreadable.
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
        # Overall confidence = average confidence of the fields we extracted.
        relevant_confidences: list[float] = []
        for name in FIELDS_BY_DOCUMENT_TYPE[document_type]:
            field = fields[name]
            if field.status == "extracted" and field.confidence is not None:
                relevant_confidences.append(field.confidence)
        overall_confidence = (
            round(mean(relevant_confidences), 4) if relevant_confidences else None
        )
        # "complete" only if every expected field was extracted.
        status = (
            "complete"
            if all(
                fields[name].status == "extracted"
                for name in FIELDS_BY_DOCUMENT_TYPE[document_type]
            )
            else "incomplete"
        )
        response = DocumentAnalysisResponse(
            document_type=document_type,
            blob_name=blob_name,
            status=status,
            fields=ExtractedDocumentFields(**fields),
            overall_confidence=overall_confidence,
            issues=issues,
        )
        # Save for next time so this PDF is never paid for twice.
        self._cache.put(
            blob_name,
            document_type,
            pdf_bytes,
            response,
            context=customer_csv_bytes,
        )
        return response

    @staticmethod
    def _unreadable(
        blob_name: str, document_type: DocumentType, issue: str
    ) -> DocumentAnalysisResponse:
        """Build the standard "could not read this document" response."""
        return DocumentAnalysisResponse(
            document_type=document_type,
            blob_name=blob_name,
            status="unreadable",
            fields=_empty_fields(document_type, "unreadable"),
            issues=[issue],
        )
