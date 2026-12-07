"""Typed API request and extraction response models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


DocumentType = Literal["acceptance_certificate", "contract"]
DocumentStatus = Literal["complete", "incomplete", "missing", "unreadable"]
FieldStatus = Literal["extracted", "missing", "unreadable", "not_applicable"]


class AnalyzeDocumentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    blob_name: str = Field(min_length=1, max_length=1024)
    document_type: DocumentType

    @field_validator("blob_name")
    @classmethod
    def validate_blob_name(cls, value: str) -> str:
        value = value.strip()
        if (
            not value
            or "\x00" in value
            or value.startswith(("/", "\\"))
            or any(part == ".." for part in value.replace("\\", "/").split("/"))
        ):
            raise ValueError("blob_name must be a relative Blob name.")
        return value


class ExtractedField(BaseModel):
    value: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    evidence: str | None = None
    source: str | None = None
    status: FieldStatus


class ExtractedDocumentFields(BaseModel):
    certificate_id: ExtractedField
    po_id: ExtractedField
    customer_name: ExtractedField
    customer_id: ExtractedField
    acceptance_status: ExtractedField
    acceptance_date: ExtractedField
    payment_terms: ExtractedField
    freight_rules: ExtractedField


class DocumentAnalysisResponse(BaseModel):
    document_type: DocumentType
    blob_name: str
    status: DocumentStatus
    fields: ExtractedDocumentFields
    overall_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    issues: list[str] = Field(default_factory=list)
