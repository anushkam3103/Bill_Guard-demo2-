import csv
from decimal import Decimal

from app.agents.prebill_agent import PrebillAgent
from app.domain.models import InvoiceEvidence, InvoiceLine
from app.domain.validators import independently_verify
from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import Repository
from data.generation.generate import generate


def _setup(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(tmp_path / "billguard.db")
    repository.seed_from_files(output)
    with (output / "train" / "labels.csv").open(newline="", encoding="utf-8") as file:
        labels = {row["invoice_id"]: row["defect_label"] for row in csv.DictReader(file)}
    return output, repository, labels


def test_prebill_flags_price_mismatch_and_passes_clean_invoice(tmp_path):
    _, repository, labels = _setup(tmp_path)
    agent = PrebillAgent()
    mismatch_id = next(key for key, value in labels.items() if value == "price_mismatch")
    clean_id = next(key for key, value in labels.items() if value == "none")

    mismatch = agent.run(repository.get_invoice(mismatch_id))
    clean = agent.run(repository.get_invoice(clean_id))

    assert mismatch.decision == "flagged"
    assert any(item.code == "price_mismatch" for item in mismatch.variances)
    assert mismatch.independently_verified
    assert clean.decision == "passed"
    assert clean.independently_verified


def test_corrupted_variance_amount_fails_independent_verification(tmp_path):
    _, repository, labels = _setup(tmp_path)
    invoice_id = next(key for key, value in labels.items() if value == "price_mismatch")
    record = repository.get_invoice(invoice_id)
    result = PrebillAgent().run(record).model_copy(deep=True)
    variance = next(item for item in result.variances if item.code == "price_mismatch")
    variance.amount += Decimal("1.00")
    evidence = InvoiceEvidence(
        invoice_id=record["invoice_id"],
        customer_id=record["customer_id"],
        invoice_number=record["invoice_number"],
        invoice_date=record["invoice_date"],
        due_date=record["due_date"],
        payment_terms=record["payment_terms"],
        lines=[InvoiceLine(**line) for line in record["lines"]],
        freight=Decimal(record["freight"]),
        stated_total=Decimal(record["stated_total"]),
        po_number=record["po_number"],
        shipment_id=record["shipment_id"],
        acceptance_id=record["acceptance_id"],
        acceptance_received=record["acceptance_received"],
        contract_freight_included=record["po"]["freight_included"],
    )

    assert not independently_verify(result, evidence, record["po"]["lines"])


def test_release_requires_a_passed_invoice_and_owner_audit(tmp_path):
    _, repository, labels = _setup(tmp_path)
    orchestrator = PrebillOrchestrator(repository)
    clean_id = next(key for key, value in labels.items() if value == "none")
    flagged_id = next(
        key for key, value in labels.items() if value == "missing_acceptance"
    )

    orchestrator.check_invoice(clean_id)
    orchestrator.check_invoice(flagged_id)
    repository.approve_invoice(clean_id, "owner@example.test", "Reviewed evidence")

    try:
        repository.approve_invoice(flagged_id, "owner@example.test", None)
    except ValueError as exc:
        assert "passed invoice" in str(exc)
    else:
        raise AssertionError("A flagged invoice must not be approved.")
    assert any(
        row["action"] == "invoice_release_approved" for row in repository.list_audit(limit=10)
    )
