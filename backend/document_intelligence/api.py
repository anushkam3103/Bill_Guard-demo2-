"""FastAPI endpoints for Stage 2 document analysis."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from azure.core.exceptions import HttpResponseError

from document_intelligence.config import AzureSettings, ConfigurationError
from document_intelligence.extraction import AzureDocumentExtractor
from document_intelligence.models import (
    AnalyzeDocumentRequest,
    DocumentAnalysisResponse,
)


app = FastAPI(
    title="Collections Pre-bill Document Intelligence",
    version="2.0.0",
    description=(
        "Read-only PDF extraction via Azure Blob Storage and "
        "Azure AI Document Intelligence."
    ),
)


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness only; does not make Azure calls or validate credentials."""
    return {"status": "ok"}


@app.post(
    "/documents/analyze",
    response_model=DocumentAnalysisResponse,
)
@app.post(
    "/documents/test-extraction",
    response_model=DocumentAnalysisResponse,
)
def analyze_document(
    request: AnalyzeDocumentRequest,
) -> DocumentAnalysisResponse:
    try:
        settings = AzureSettings.from_environment()
    except ConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    extractor = AzureDocumentExtractor(settings)
    try:
        return extractor.analyze(request.blob_name, request.document_type)
    except HttpResponseError as error:
        raise HTTPException(
            status_code=502,
            detail="An Azure document service request failed.",
        ) from error
    finally:
        # Close both Azure SDK clients even when extraction raises an error.
        extractor.close()
