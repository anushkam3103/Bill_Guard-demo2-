import csv
import json
from decimal import Decimal

from fastapi.testclient import TestClient

import app.main as app_main
from app.agents.mock_agent import MockAgent
from app.domain.models import InvoiceEvidence, InvoiceLine
from app.domain.validators import evaluate_prebill_record, independently_verify
from app.services.orchestrator import BillGuardOrchestrator
from app.services.repository import Repository
from data.generation.generate import generate


# read the training labels by invoice id so the test can find specific cases.
def _training_labels(directory):
    # open this resource and let the context manager close or clean it up afterward.
    with (directory / "train" / "labels.csv").open(newline="", encoding="utf-8") as file:
        return {row["invoice_id"]: row["defect_label"] for row in csv.DictReader(file)}


# check that the generator creates the expected synthetic split.
def test_generator_creates_required_labeled_dataset_and_split(tmp_path):
    output = tmp_path / "generated"
    manifest = generate(output)

    assert manifest["customers"] == 15
    assert manifest["purchase_orders"] == 300
    assert manifest["invoices"] == 400
    assert manifest["train_invoices"] == 320
    assert manifest["test_invoices"] == 80
    assert manifest["defect_counts"]["none"] == 280
    assert manifest["defect_counts"]["missing_acceptance"] == 20
    assert manifest["defect_counts"]["duplicate_invoice"] == 20
    assert manifest["train_defect_counts"]["none"] == 224
    assert manifest["test_defect_counts"]["none"] == 56
    assert manifest["train_defect_counts"]["price_mismatch"] == 16
    assert manifest["test_defect_counts"]["price_mismatch"] == 4
    assert len(list((output / "evidence" / "acceptances").glob("*.pdf"))) == 380
    assert json.loads((output / "test" / "invoices.json").read_text(encoding="utf-8"))


# compare one known bad invoice and one clean invoice through the mock agent.
def test_mock_prebill_catches_seeded_defect_and_passes_clean_case(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    agent = MockAgent()
    labels = _training_labels(output)

    defect = next(
        row
        # go through each item one at a time.
        for row in repository.list_invoices(limit=500)
        # check whether this value matches what I need here.
        if labels[row["invoice_id"]] == "price_mismatch"
    )
    clean = next(
        row for row in repository.list_invoices(limit=500) if labels[row["invoice_id"]] == "none"
    )

    defect_result = agent.prebill(repository.get_invoice(defect["invoice_id"]))
    clean_result = agent.prebill(repository.get_invoice(clean["invoice_id"]))

    assert defect_result.decision == "flagged"
    assert any(item.code == "price_mismatch" for item in defect_result.variances)
    assert defect_result.independently_verified
    assert clean_result.decision == "passed"
    assert clean_result.independently_verified


def test_prebill_reports_which_evidence_documents_matched(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    clean_id = next(invoice_id for invoice_id, label in labels.items() if label == "none")
    terms_id = next(
        invoice_id for invoice_id, label in labels.items() if label == "wrong_payment_terms"
    )

    clean_record = repository.get_invoice(clean_id)
    terms_record = repository.get_invoice(terms_id)
    assert clean_record is not None
    assert terms_record is not None
    clean = MockAgent().prebill(clean_record)
    flagged = MockAgent().prebill(terms_record)
    clean_checks = {check.document: check.status for check in clean.evidence_checks}
    flagged_checks = {check.document: check.status for check in flagged.evidence_checks}

    assert clean.decision == "passed"
    assert clean_checks["Purchase order"] == "matched"
    assert clean_checks["Shipment record"] == "present"
    assert clean_checks["Acceptance certificate"] == "matched"
    assert clean_checks["PO terms and freight"] == "matched"
    assert flagged.decision == "flagged"
    assert flagged_checks["Purchase order"] == "mismatch"
    assert flagged_checks["PO terms and freight"] == "mismatch"


def test_prebill_preserves_every_seeded_defect_rule(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    defect_codes = {
        "price_mismatch": "price_mismatch",
        "quantity_overbilled": "quantity_overbilled",
        "freight_when_included": "freight_when_included",
        "missing_acceptance": "missing_acceptance",
        "wrong_payment_terms": "wrong_payment_terms",
        "duplicate_invoice": "duplicate_invoice",
    }
    expected_guidance = {
        "price_mismatch": "unit price against po",
        "quantity_overbilled": "billed quantity",
        "freight_when_included": "removal of the freight charge",
        "missing_acceptance": "signed acceptance certificate",
        "wrong_payment_terms": "payment terms that match po",
        "duplicate_invoice": "resolve it before processing",
    }
    hold_labels = {"missing_acceptance", "duplicate_invoice"}

    for label, expected_code in defect_codes.items():
        invoice = next(
            row for row in repository.list_invoices(limit=500) if labels[row["invoice_id"]] == label
        )
        result = MockAgent().prebill(repository.get_invoice(invoice["invoice_id"]))
        expected_decision = "needs_review" if label in hold_labels else "flagged"
        assert result.decision == expected_decision
        assert expected_code in {item.code for item in result.variances}
        assert result.independently_verified == (expected_decision != "needs_review")
        assert expected_guidance[label] in result.draft_fix.casefold()
        if expected_decision == "needs_review":
            assert "hold for manual review" in result.draft_fix.casefold()
        assert "do not release" in result.draft_fix.casefold()


# deliberately corrupt an amount to verify the independent checker catches it.
def test_prebill_verifier_rejects_corrupted_variance_amount(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    invoice = next(
        row
        # go through each item one at a time.
        for row in repository.list_invoices(limit=500)
        # check whether this value matches what I need here.
        if labels[row["invoice_id"]] == "price_mismatch"
    )
    record = repository.get_invoice(invoice["invoice_id"])
    assert record is not None
    result = MockAgent().prebill(record).model_copy(deep=True)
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


# confirm release is blocked for bad invoices and audit is written for approved ones.
def test_prebill_returns_needs_review_for_missing_or_malformed_source_data():
    missing = evaluate_prebill_record({"invoice_id": "INV-MISSING", "po": {}})
    malformed = evaluate_prebill_record(
        {
            "invoice_id": "INV-BAD",
            "customer_id": "CUST-001",
            "invoice_number": "INV-BAD",
            "invoice_date": "not-a-date",
            "due_date": "2026-01-01",
            "payment_terms": "Net 30",
            "lines": [
                {
                    "description": "Sample part",
                    "quantity": "1",
                    "unit": "each",
                    "unit_price": "10.00",
                    "amount": "10.00",
                }
            ],
            "freight": "0.00",
            "stated_total": "0.00",
            "po_number": "PO-00001",
            "acceptance_received": True,
            "po": {
                "terms": "Net 30",
                "freight_included": False,
                "lines": [
                    {
                        "description": "Sample part",
                        "quantity": "1",
                        "unit": "each",
                        "unit_price": "10.00",
                    }
                ],
            },
        }
    )

    assert missing.decision == "needs_review"
    assert missing.variances[0].code == "missing_required_field"
    assert "hold for manual review" in missing.draft_fix.casefold()
    assert "required invoice" in missing.draft_fix.casefold()
    assert malformed.decision == "needs_review"
    assert malformed.variances[0].code == "malformed_invoice_data"


def test_prebill_flags_unit_and_invoice_line_amount_mismatches(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    clean = next(
        row for row in repository.list_invoices(limit=500) if labels[row["invoice_id"]] == "none"
    )
    record = repository.get_invoice(clean["invoice_id"])
    assert record is not None

    record["lines"][0]["unit"] = "case"
    record["lines"][0]["amount"] = str(Decimal(record["lines"][0]["amount"]) + Decimal("1.00"))
    result = evaluate_prebill_record(record)
    reason_codes = {item.code for item in result.variances}

    assert result.decision == "flagged"
    assert {"unit_mismatch", "line_amount_mismatch"}.issubset(reason_codes)


def test_prebill_keeps_duplicate_detection_and_holds_ambiguous_line_matches(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    duplicate = next(
        row
        for row in repository.list_invoices(limit=500)
        if labels[row["invoice_id"]] == "duplicate_invoice"
    )
    duplicate_result = MockAgent().prebill(repository.get_invoice(duplicate["invoice_id"]))
    clean = next(
        row for row in repository.list_invoices(limit=500) if labels[row["invoice_id"]] == "none"
    )
    record = repository.get_invoice(clean["invoice_id"])
    assert record is not None
    record["po"]["lines"].append(dict(record["po"]["lines"][0]))
    ambiguous_result = evaluate_prebill_record(record)

    assert any(item.code == "duplicate_invoice" for item in duplicate_result.variances)
    assert ambiguous_result.decision == "needs_review"
    assert any(item.code == "ambiguous_line_match" for item in ambiguous_result.variances)
    assert not ambiguous_result.independently_verified
    assert "hold for manual review" in ambiguous_result.draft_fix.casefold()
    assert "do not release" in ambiguous_result.draft_fix.casefold()


def test_adk_and_mock_use_the_same_deterministic_prebill_result(tmp_path):
    from app.agents.adk_runtime import AdkAgent

    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    record = repository.get_invoice("INVOICE-00041")
    assert record is not None
    adk_agent = object.__new__(AdkAgent)

    assert adk_agent.prebill(record).model_dump(mode="json") == MockAgent().prebill(
        record
    ).model_dump(mode="json")


def test_prebill_api_reads_persists_and_exposes_audit_result(tmp_path, monkeypatch):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    clean = next(
        row for row in repository.list_invoices(limit=500) if labels[row["invoice_id"]] == "none"
    )
    flagged = next(
        row
        for row in repository.list_invoices(limit=500)
        if labels[row["invoice_id"]] == "price_mismatch"
    )
    orchestrator = BillGuardOrchestrator(repository, MockAgent())
    monkeypatch.setattr(app_main, "DATA_DIR", tmp_path / "not-present")
    monkeypatch.setattr(app_main, "repository", repository)
    monkeypatch.setattr(app_main, "orchestrator", orchestrator)

    with TestClient(app_main.app) as client:
        checked = client.post(f"/api/invoices/{clean['invoice_id']}/check")
        checked_flagged = client.post(f"/api/invoices/{flagged['invoice_id']}/check")
        listed = client.get("/api/invoices?status=passed")
        audit = client.get("/api/audit")

    assert checked.status_code == 200
    assert checked.json()["decision"] == "passed"
    assert checked_flagged.status_code == 200
    assert checked_flagged.json()["decision"] == "flagged"
    assert "unit price against po" in checked_flagged.json()["draft_fix"].casefold()
    assert any(row["invoice_id"] == clean["invoice_id"] for row in listed.json())
    prebill_event = next(
        row
        for row in audit.json()
        if row["action"] == "prebill_checked"
        and row["detail"]["invoice_id"] == clean["invoice_id"]
    )
    assert prebill_event["detail"]["invoice_id"] == clean["invoice_id"]
    assert prebill_event["detail"]["decision"] == "passed"


def test_invoice_detail_api_returns_supporting_records_without_training_labels(
    tmp_path, monkeypatch
):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    monkeypatch.setattr(app_main, "DATA_DIR", output)
    monkeypatch.setattr(app_main, "repository", repository)
    missing_acceptance = next(
        row
        for row in json.loads((output / "train" / "invoices.json").read_text(encoding="utf-8"))
        if row["acceptance_id"] is None
    )

    with TestClient(app_main.app) as client:
        response = client.get("/api/invoices/INVOICE-00018")
        certificate = client.get(
            "/api/invoices/INVOICE-00018/documents/acceptance"
        )
        missing_certificate = client.get(
            f"/api/invoices/{missing_acceptance['invoice_id']}/documents/acceptance"
        )

    assert response.status_code == 200
    detail = response.json()
    assert detail["po"]["po_number"] == "PO-00018"
    assert detail["shipment"]["shipment_id"] == "SHIP-00018"
    assert detail["acceptance"]["signed"]
    assert "labels" not in detail
    assert "customer" not in detail
    assert certificate.status_code == 200
    assert certificate.headers["content-type"] == "application/pdf"
    assert "inline" in certificate.headers["content-disposition"]
    assert certificate.content.startswith(b"%PDF-1.4")
    assert missing_certificate.status_code == 404


def test_correction_proposal_is_read_only_and_reviewer_comments_are_audited(
    tmp_path, monkeypatch
):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    invoice = next(
        row
        for row in repository.list_invoices(limit=500)
        if labels[row["invoice_id"]] == "price_mismatch"
    )
    original = repository.get_invoice(invoice["invoice_id"])
    monkeypatch.setattr(app_main, "DATA_DIR", output)
    monkeypatch.setattr(app_main, "repository", repository)
    monkeypatch.setattr(app_main, "orchestrator", BillGuardOrchestrator(repository, MockAgent()))

    with TestClient(app_main.app) as client:
        checked = client.post(f"/api/invoices/{invoice['invoice_id']}/check")
        draft = checked.json()["correction_draft"]
        edit_attempt = client.put(
            f"/api/invoices/{invoice['invoice_id']}/correction-draft",
            json={"draft_id": draft["draft_id"]},
        )
        revalidation_attempt = client.post(
            f"/api/invoices/{invoice['invoice_id']}/correction-draft/approve",
            json={"reviewer_email": "reviewer@example.test"},
        )
        comment = client.post(
            f"/api/invoices/{invoice['invoice_id']}/correction-draft/comments",
            json={
                "reviewer_email": "reviewer@example.test",
                "comment": "Please confirm the corrected unit price with the supplier.",
            },
        )
        detail = client.get(f"/api/invoices/{invoice['invoice_id']}")

    assert checked.status_code == 200
    assert draft["status"] == "draft"
    assert edit_attempt.status_code == 404
    assert revalidation_attempt.status_code == 404
    assert comment.status_code == 201
    assert comment.json()["comment"]["comment"] == (
        "Please confirm the corrected unit price with the supplier."
    )
    assert detail.json()["correction_draft"]["proposed"] == draft["proposed"]
    assert detail.json()["correction_draft"]["comments"][0]["comment"] == (
        "Please confirm the corrected unit price with the supplier."
    )
    assert repository.get_invoice(invoice["invoice_id"])["lines"] == original["lines"]
    assert repository.get_invoice(invoice["invoice_id"])["stated_total"] == original["stated_total"]
    audit = repository.list_audit(limit=20)
    assert any(row["action"] == "correction_draft_comment_added" for row in audit)


def test_hold_evidence_requires_attestation_before_it_can_clear_missing_acceptance(
    tmp_path, monkeypatch
):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    labels = _training_labels(output)
    invoice = next(
        row
        for row in repository.list_invoices(limit=500)
        if labels[row["invoice_id"]] == "missing_acceptance"
    )
    monkeypatch.setattr(app_main, "DATA_DIR", output)
    monkeypatch.setattr(app_main, "repository", repository)
    monkeypatch.setattr(app_main, "orchestrator", BillGuardOrchestrator(repository, MockAgent()))

    with TestClient(app_main.app) as client:
        initial = client.post(f"/api/invoices/{invoice['invoice_id']}/check")
        unattested = client.post(
            f"/api/invoices/{invoice['invoice_id']}/evidence",
            params={
                "document_type": "acceptance_certificate",
                "reviewer_email": "reviewer@example.test",
                "filename": "certificate.pdf",
                "invoice_matches": "false",
                "signed": "true",
            },
            content=b"%PDF-1.4\nsynthetic test document",
            headers={"Content-Type": "application/pdf"},
        )
        attested = client.post(
            f"/api/invoices/{invoice['invoice_id']}/evidence",
            params={
                "document_type": "acceptance_certificate",
                "reviewer_email": "reviewer@example.test",
                "filename": "certificate.pdf",
                "invoice_matches": "true",
                "signed": "true",
            },
            content=b"%PDF-1.4\nsynthetic test document",
            headers={"Content-Type": "application/pdf"},
        )
        detail = client.get(f"/api/invoices/{invoice['invoice_id']}")

    assert initial.json()["decision"] == "needs_review"
    assert unattested.status_code == 200
    assert unattested.json()["validation"]["decision"] == "needs_review"
    assert attested.status_code == 200
    assert attested.json()["validation"]["decision"] == "passed"
    assert detail.json()["acceptance"]["source"] == "reviewer_upload"
    assert len(detail.json()["reviewer_evidence"]) == 2
    uploaded = client.get(detail.json()["reviewer_evidence"][0]["url"])
    assert uploaded.status_code == 200
    assert uploaded.content.startswith(b"%PDF-1.4")


def test_invoice_queue_uses_review_state_with_legacy_invoice_columns(tmp_path, monkeypatch):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    monkeypatch.setattr(app_main, "repository", repository)

    with repository.connection() as conn:
        conn.execute("ALTER TABLE invoices ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'")
        conn.execute("ALTER TABLE invoices ADD COLUMN prebill_json TEXT")

    result = {"decision": "passed", "explanation": "Invoice matches its source evidence."}
    repository.save_prebill("INVOICE-00001", result)

    listed = next(
        row for row in repository.list_invoices(limit=500) if row["invoice_id"] == "INVOICE-00001"
    )
    passed = next(
        row
        for row in repository.list_invoices(status="passed", limit=500)
        if row["invoice_id"] == "INVOICE-00001"
    )

    assert listed["status"] == "passed"
    assert json.loads(listed["prebill_json"]) == result
    assert passed["status"] == "passed"
    assert "review_status" not in listed
    assert "review_prebill_json" not in listed

    api_invoice = next(
        row for row in app_main.invoices(status="passed", limit=500)
        if row["invoice_id"] == "INVOICE-00001"
    )
    assert api_invoice["status"] == "passed"
    assert "defect_label" not in api_invoice
    assert "prebill_json" not in api_invoice


def test_release_requires_a_passed_invoice_and_owner_audit(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    agent = MockAgent()
    labels = _training_labels(output)
    clean = next(
        row for row in repository.list_invoices(limit=500) if labels[row["invoice_id"]] == "none"
    )
    flagged = next(
        row
        # go through each item one at a time.
        for row in repository.list_invoices(limit=500)
        # check whether this value matches what I need here.
        if labels[row["invoice_id"]] == "missing_acceptance"
    )

    # go through each item one at a time.
    for row in (clean, flagged):
        repository.save_prebill(
            row["invoice_id"],
            agent.prebill(repository.get_invoice(row["invoice_id"])).model_dump(mode="json"),
        )
    repository.approve_invoice(clean["invoice_id"], "owner@example.test", "Reviewed evidence")

    # try this operation and handle a failure if it happens.
    try:
        repository.approve_invoice(flagged["invoice_id"], "owner@example.test", None)
    except ValueError as exc:
        assert "passed invoice" in str(exc)
    else:
        raise AssertionError("A flagged invoice must not be released.")
    assert repository.list_audit(limit=10)[0]["action"] == "invoice_release_approved"


# check the overdue escalation and the promise-to-pay pause behavior.
def test_sixty_day_overdue_escalation_and_promise_to_pay_pause(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    agent = MockAgent()
    orchestrator = BillGuardOrchestrator(repository, agent)
    invoice = repository.get_invoice("INVOICE-00041")
    assert invoice is not None
    result = orchestrator.check_invoice(invoice["invoice_id"])
    assert result["decision"] == "passed"
    repository.approve_invoice(invoice["invoice_id"], "owner@example.test", None)

    drafts = orchestrator.collections_sweep()
    escalation = next(row for row in drafts if row["invoice_id"] == invoice["invoice_id"])
    assert escalation["days_overdue"] == 60
    assert escalation["action"] == "escalation"

    reply = orchestrator.process_reply("REPLY-0006")
    assert reply["classification"] == "promise_to_pay"
    next_sweep = orchestrator.collections_sweep()
    assert all(row["invoice_id"] != invoice["invoice_id"] for row in next_sweep)


# test that a corrupted collection calculation is saved but needs review.
def test_collection_arithmetic_failure_is_not_approvable_and_is_persisted(tmp_path):
    output = tmp_path / "generated"
    generate(output)
    repository = Repository(f"sqlite:///{tmp_path / 'billguard.db'}")
    repository.seed_from_files(output)
    agent = MockAgent()
    orchestrator = BillGuardOrchestrator(repository, agent)
    invoice = repository.get_invoice("INVOICE-00041")
    assert invoice is not None
    orchestrator.check_invoice(invoice["invoice_id"])
    repository.approve_invoice(invoice["invoice_id"], "owner@example.test", None)

    original_collection_drafts = agent.collection_drafts

    # use corrupted_collection_drafts here to keep this part of the logic easy to find and reuse.
    def corrupted_collection_drafts(records):
        drafts = original_collection_drafts(records)
        drafts[0].days_overdue += 1
        return drafts

    agent.collection_drafts = corrupted_collection_drafts
    drafts = orchestrator.collections_sweep()
    checked = next(row for row in drafts if row["invoice_id"] == invoice["invoice_id"])

    assert checked["status"] == "needs_review"
    stored = repository.list_collection_drafts()[0]
    assert stored["status"] == "needs_review"
    assert stored["risk_rationale"]
    assert stored["calculation_working"]
