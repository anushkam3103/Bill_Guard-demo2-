import hashlib
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse

from app.config import get_settings
from app.domain.corrections import (
    build_correction_proposal,
    invoice_correction_values,
)
from app.domain.models import PrebillResult
from app.schemas import ApprovalRequest, ReplyRequest, ReviewerCommentRequest
from app.services.orchestrator import BillGuardOrchestrator
from app.services.repository import Repository

DATA_DIR = Path("data/generated")
MAX_REVIEW_PDF_BYTES = 10 * 1024 * 1024
# created these once at app startup so every route can share the same repository and workflow state.
repository = Repository()
orchestrator = BillGuardOrchestrator(repository)



@asynccontextmanager
# seeded the app data once when it starts, and keep the app connection alive while it is running.
async def lifespan(_: FastAPI):
    # checked this condition before deciding what to do next.
    if DATA_DIR.exists():
        repository.seed_from_files(DATA_DIR)
    yield


app = FastAPI(title="BillGuard", version="0.1.0", lifespan=lifespan)



@app.get("/", include_in_schema=False)
# This serves the small dashboard page from the app folder.
def home() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "index.html")



@app.get("/api/health")
# use this to confirm the app is up and which agent mode is active.
def health() -> dict[str, str]:
    return {"status": "ok", "agent_mode": get_settings().agent_mode}



@app.get("/api/dashboard")
# gathered the counts shown across the dashboard.
def dashboard() -> dict[str, Any]:
    return repository.dashboard()



@app.get("/api/invoices")
# get the invoice queue, with a status filter and a safe page limit.
def invoices(
    status: str | None = Query(default=None), limit: int = Query(default=100, ge=1, le=500)
):
    rows = repository.list_invoices(status=status, limit=limit)
    # I go through each item one at a time.
    for row in rows:
        row.pop("defect_label", None)
        row.pop("prebill_json", None)
    return rows


@app.get("/api/invoices/{invoice_id}")
def invoice_detail(invoice_id: str) -> dict[str, Any]:
    record = repository.get_invoice(invoice_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    record.pop("customer", None)
    record.pop("labels", None)
    return record


@app.get("/api/invoices/{invoice_id}/documents/acceptance")
def acceptance_document(invoice_id: str) -> FileResponse:
    record = repository.get_invoice(invoice_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    acceptance = record.get("acceptance")
    if not acceptance or not acceptance.get("document_path"):
        raise HTTPException(status_code=404, detail="Acceptance certificate not found.")

    if acceptance.get("document_id"):
        document_path = _uploaded_evidence_path(invoice_id, acceptance["document_id"])
    else:
        acceptance_root = (DATA_DIR / "evidence" / "acceptances").resolve()
        document_path = (DATA_DIR / acceptance["document_path"]).resolve()
        if document_path.parent != acceptance_root:
            document_path = None
    if document_path is None or not document_path.is_file():
        raise HTTPException(status_code=404, detail="Acceptance certificate not found.")
    return FileResponse(
        document_path,
        media_type="application/pdf",
        filename=document_path.name,
        content_disposition_type="inline",
    )


@app.get("/api/invoices/{invoice_id}/evidence/{document_id}")
def reviewer_evidence_document(invoice_id: str, document_id: str) -> FileResponse:
    document_path = _uploaded_evidence_path(invoice_id, document_id)
    if document_path is None:
        raise HTTPException(status_code=404, detail="Supporting document not found.")
    return FileResponse(
        document_path,
        media_type="application/pdf",
        filename=document_path.name,
        content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )



@app.post("/api/invoices/{invoice_id}/check")
# run the pre-bill check here, then turn missing or bad results into an API response.
def check_invoice(invoice_id: str) -> dict[str, Any]:
    # I try this operation and handle a failure if it happens.
    try:
        return _check_invoice_with_correction(invoice_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Invoice not found.") from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/invoices/{invoice_id}/correction-draft/comments", status_code=201)
def add_correction_draft_comment(
    invoice_id: str, request: ReviewerCommentRequest
) -> dict[str, Any]:
    if repository.get_invoice(invoice_id) is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    comment = request.comment.strip()
    if not comment:
        raise HTTPException(status_code=422, detail="Comment cannot be empty.")
    try:
        saved = repository.add_correction_draft_comment(
            invoice_id, request.reviewer_email, comment
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Correction draft not found.") from exc
    return {"comment": saved}


@app.post("/api/invoices/{invoice_id}/evidence")
async def upload_review_evidence(
    invoice_id: str,
    request: Request,
    document_type: Literal["acceptance_certificate", "shipment_record", "other"] = Query(...),
    reviewer_email: str = Query(..., min_length=3, max_length=254),
    filename: str = Query(..., min_length=1, max_length=255),
    invoice_matches: bool = Query(default=False),
    signed: bool = Query(default=False),
    po_matches: bool = Query(default=False),
    shipment_reference: str | None = Query(default=None, max_length=120),
) -> dict[str, Any]:
    if repository.get_invoice(invoice_id) is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip()
    if content_type.casefold() != "application/pdf":
        raise HTTPException(status_code=415, detail="Only PDF supporting documents are accepted.")

    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_REVIEW_PDF_BYTES:
            raise HTTPException(status_code=413, detail="PDF exceeds the 10 MB limit.")
        content.extend(chunk)
    if not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="Uploaded file is not a valid PDF.")

    attestation = {
        "invoice_matches": invoice_matches,
        "signed": signed if document_type == "acceptance_certificate" else False,
        "po_matches": po_matches if document_type == "shipment_record" else False,
        "shipment_reference": (
            shipment_reference.strip()
            if document_type == "shipment_record" and shipment_reference
            else None
        ),
    }
    document_id = str(uuid4())
    relative_path = Path("evidence") / "reviewer_uploads" / f"{document_id}.pdf"
    evidence_root = (DATA_DIR / "evidence" / "reviewer_uploads").resolve()
    document_path = (DATA_DIR / relative_path).resolve()
    if document_path.parent != evidence_root:
        raise HTTPException(status_code=400, detail="Invalid supporting document path.")
    document_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        document_path.write_bytes(content)
        evidence = repository.save_reviewer_evidence(
            document_id=document_id,
            invoice_id=invoice_id,
            document_type=document_type,
            original_filename=filename,
            storage_path=relative_path.as_posix(),
            size_bytes=len(content),
            content_sha256=hashlib.sha256(content).hexdigest(),
            reviewer_email=reviewer_email,
            attestation=attestation,
        )
    except (OSError, sqlite3.Error):
        document_path.unlink(missing_ok=True)
        raise

    try:
        validation = _check_invoice_with_correction(invoice_id)
    except (KeyError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"evidence": evidence, "validation": validation}



@app.post("/api/invoices/{invoice_id}/approve-release")
# only release a passed invoice, and I record the owner approval.
def approve_invoice(invoice_id: str, request: ApprovalRequest) -> dict[str, str]:
    _require_owner(request.owner_email)
    # I try this operation and handle a failure if it happens.
    try:
        repository.approve_invoice(invoice_id, request.owner_email, request.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Invoice not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "released", "invoice_id": invoice_id, "delivery": "mock_business_system"}



@app.post("/api/collections/sweep")
# run the collections sweep and return the drafts for someone to review.
def collections_sweep() -> dict[str, Any]:
    # try this operation and handle a failure if it happens.
    try:
        drafts = orchestrator.collections_sweep()
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"created": len(drafts), "drafts": drafts}



@app.get("/api/collections/drafts")
# build the next collection action, but leave every draft waiting for approval.
def collection_drafts():
    return repository.list_collection_drafts()



@app.post("/api/collections/drafts/{draft_id}/approve-send")
# An owner approves a draft here; the send itself stays simulated.
def approve_collection(draft_id: str, request: ApprovalRequest) -> dict[str, str]:
    _require_owner(request.owner_email)
    #  try this operation and handle a failure if it happens.
    try:
        repository.approve_collection_draft(draft_id, request.owner_email, request.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Collection draft not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    draft = next(
        (row for row in repository.list_collection_drafts() if row["draft_id"] == draft_id), None
    )
    # check whether this value matches what I need here.
    if draft and draft["action"] == "call_task":
        return {"status": "approved_task", "draft_id": draft_id, "delivery": "internal_task"}
    return {
        "status": "sent_mock",
        "draft_id": draft_id,
        "recipient_domain": get_settings().test_inbox_domain,
    }



@app.post("/api/replies/process")
# classify and save a customer reply, with special handling when it is a dispute.
def process_reply(request: ReplyRequest) -> dict[str, Any]:
    # try this operation and handle a failure if it happens.
    try:
        return orchestrator.process_reply(request.reply_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Reply not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



@app.get("/api/replies")
# list the most recent replies I have processed or loaded.
def replies():
    # use the database connection only inside this block so it closes cleanly.
    with repository.connection() as conn:
        rows = conn.execute(
            "SELECT reply_id,customer_id,invoice_id,text,received_at,classification,processed_at "
            "FROM replies ORDER BY reply_id LIMIT 100"
        ).fetchall()
    return [dict(row) for row in rows]



@app.get("/api/audit")
# expose the audit trail so changes are easy to trace.
def audit(limit: int = Query(default=100, ge=1, le=500)):
    return repository.list_audit(limit)


def _check_invoice_with_correction(invoice_id: str) -> dict[str, Any]:
    result = orchestrator.check_invoice(invoice_id)
    record = repository.get_invoice(invoice_id)
    if record is None:
        raise KeyError(invoice_id)
    proposal = build_correction_proposal(record, PrebillResult.model_validate(result))
    correction_draft = (
        repository.create_correction_draft(
            invoice_id,
            invoice_correction_values(record),
            proposal,
            "mock-agent",
        )
        if proposal
        else repository.get_correction_draft(invoice_id)
    )
    result["correction_draft"] = correction_draft
    return result


def _uploaded_evidence_path(invoice_id: str, document_id: str) -> Path | None:
    relative_path = repository.get_reviewer_evidence_path(invoice_id, document_id)
    if relative_path is None:
        return None
    evidence_root = (DATA_DIR / "evidence" / "reviewer_uploads").resolve()
    document_path = (DATA_DIR / relative_path).resolve()
    if (
        document_path.parent != evidence_root
        or document_path.suffix.casefold() != ".pdf"
        or not document_path.is_file()
    ):
        return None
    return document_path


# check that the person approving matches the configured owner before allowing a change.
def _require_owner(owner_email: str) -> None:
    expected = get_settings().approval_owner_email.strip().casefold()
    # check whether this value matches what I need here.
    if owner_email.strip().casefold() != expected:
        raise HTTPException(
            status_code=403, detail="Approval requires the configured invoice owner."
        )
