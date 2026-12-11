# Stage 1 pre-bill validation

## Local baseline

Before the local improvements, the existing workflow suite passed **6 tests**. Those tests
covered synthetic data generation, clean and defective invoice checks, arithmetic verification,
release approval and audit logging, and collection behavior.

After the local improvements, the suite passes **17 tests**. The added cases cover all seeded
defect categories, malformed source data, unit and line-amount mismatches, duplicate invoices,
ambiguous PO matching, shared mock/ADK validation, checking and persisting a result through
FastAPI, read-only correction proposals with audited comments, and reviewer-attested evidence
uploads.

Run the local checks with:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check app\domain\validators.py app\agents\mock_agent.py app\agents\adk_runtime.py app\domain\models.py tests\test_synthetic_workflow.py
```

## Current validation flow

`evaluate_prebill_record` in `app/domain/validators.py` is the deterministic validation entry
point. Both `MockAgent.prebill` and `AdkAgent.prebill` call it, so the model path cannot replace or
skip the financial rules. The result is a `PrebillResult` with one of these decisions:

- `passed`: the available invoice and evidence passed the checks.
- `flagged`: a deterministic validation rule found a discrepancy. This keeps the existing API
  and release gate compatible.
- `needs_review`: required data is missing or malformed, or matching is ambiguous.

Reason codes and available expected/actual values are returned in `variances`. The orchestrator
loads invoice evidence, stores the result, and writes the pre-bill audit event. Release remains
owner-approved and only a `passed` result can be released.

Flagged and `needs_review` results also include a deterministic mock next-step suggestion in
`draft_fix`. It is displayed as unsent guidance only; it does not alter the invoice or authorize
release. A future Foundry draft generator can replace this suggestion while preserving the
validation decision and owner-approval gate.

## Reviewer correction and evidence flow

For `flagged` invoices, the local demo creates a separate correction proposal only when every
reported variance is in the supported correction set and the source evidence is unambiguous.
The reviewer can view the static suggestion and add audited comments. The reviewer cannot edit or
apply the suggestion, and the original submitted invoice is not modified. Source documents are
loaded into the review screen only after the reviewer runs validation.

For `needs_review`, the reviewer can attach a PDF and attest that its source details match the
invoice (plus signature for acceptance certificates, or PO match and shipment reference for
shipment records). Unattested documents are stored for review but do not clear a hold. Revalidation
uses only evidence with the required attestations. Uploads are limited to 10 MB, PDF content, and
are stored locally with file metadata and an audit event.

## Checks covered locally

- Exact normalized description matching between invoice and PO lines.
- Ambiguous/reused PO line matches go to `needs_review`; unmatched invoice lines are flagged.
- Overbilled quantities, unit mismatches, and unit-price mismatches.
- Reconciliation of each invoice line amount against quantity multiplied by unit price.
- Invoice total and freight checks, payment terms, acceptance, shipment, and duplicate invoice
  checks.
- Invalid or missing required fields, non-finite numbers, and invalid numeric ranges go to
  `needs_review` instead of being silently defaulted.

## Known limitations and next work

- Inputs are already structured records. PDF/OCR extraction, field-level extraction confidence,
  source-document references, and Foundry/Document Intelligence integration are not implemented.
- Tax fields do not exist in the current invoice or PO schemas or synthetic fixtures, so tax
  validation needs an agreed source and representation before it can be added.
- Underbilled/partial quantities are not rejected yet; the business rule for partial invoicing
  needs confirmation.
- Matching uses normalized exact descriptions. Fuzzy matching is intentionally avoided so a
  weak match cannot make a release decision.
- `flagged` remains the hard-failure value for backward compatibility. If the wider API contract
  requires `failed` instead, that mapping should be agreed before changing persisted status values.
- The ADK pre-bill path currently returns the deterministic result directly. Model-generated
  evidence summaries or recommendations can be added later, but must not change its decision,
  reason codes, or calculations.
- Uploaded evidence is reviewer-attested structured metadata; PDF/OCR extraction and independent
  verification of uploaded document contents are not implemented. Reviewers remain responsible
  for confirming the source details before attesting.
- Local integration uses SQLite and the current FastAPI endpoints. Production storage, identity,
  and MCP/tool access are separate architecture work and are not required for this local
  validation improvement.
