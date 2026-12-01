from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from app.config import APPROVAL_OWNER_EMAIL, DATA_DIR
from app.domain.models import ApprovalRequest
from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import Repository

repository = Repository()
orchestrator = PrebillOrchestrator(repository)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if DATA_DIR.exists():
        repository.seed_from_files(DATA_DIR)
    yield


app = FastAPI(title="BillGuard Stage 1 - Pre-bill Validation", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "stage": "prebill_validation"}


@app.get("/api/invoices")
def invoices(
    status: str | None = Query(default=None), limit: int = Query(default=100, ge=1, le=500)
):
    return repository.list_invoices(status=status, limit=limit)


@app.post("/api/invoices/{invoice_id}/check")
def check_invoice(invoice_id: str) -> dict[str, Any]:
    try:
        return orchestrator.check_invoice(invoice_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Invoice not found.") from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/invoices/{invoice_id}/approve-release")
def approve_invoice(invoice_id: str, request: ApprovalRequest) -> dict[str, str]:
    _require_owner(request.owner_email)
    try:
        repository.approve_invoice(invoice_id, request.owner_email, request.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Invoice not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "released", "invoice_id": invoice_id, "delivery": "mock_business_system"}


@app.get("/api/audit")
def audit(limit: int = Query(default=100, ge=1, le=500)):
    return repository.list_audit(limit)


def _require_owner(owner_email: str) -> None:
    if owner_email.strip().casefold() != APPROVAL_OWNER_EMAIL.strip().casefold():
        raise HTTPException(
            status_code=403, detail="Approval requires the configured invoice owner."
        )
