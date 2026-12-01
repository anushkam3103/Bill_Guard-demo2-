# BillGuard — Stage 1: Pre-bill Validation

This branch contains only the Stage 1 invoice validation workflow. It compares synthetic
invoices with purchase orders, shipment records, acceptance certificates, and contract terms.
It independently verifies financial calculations, flags discrepancies, records audit events,
and requires owner approval before an invoice can be released.

The local agent is deterministic and offline. No real invoice is released, and no external
business system or email service is connected. The owner-email check is for demo use only, not
production authentication.

## Project layout

```text
app/
  agents/       Stage 1 pre-bill agent
  domain/       Invoice models and independent validators
  services/     Stage 1 workflow and SQLite persistence
data/
  generation/   Deterministic synthetic-data generator
  generated/    Generated train/test evidence and labels
  runtime/      Local SQLite database
tests/          Stage 1 validation and approval tests
```

## Run locally

Requires Python 3.11 or newer.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m data.generation.generate --output data/generated
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` to try the API.

- `GET /api/invoices` lists seeded training invoices.
- `POST /api/invoices/{invoice_id}/check` runs pre-bill validation.
- `POST /api/invoices/{invoice_id}/approve-release` releases only a passed invoice after owner
  approval.
- `GET /api/audit` lists review and approval events.

The demo owner is `owner@example.test`. Use a clean invoice such as `INVOICE-00041` for the
approval flow. A seeded defect should return `decision: flagged` with its variance details.

## Tests

```powershell
pytest
ruff check .
```

This branch does not include Stage 2 collections workflows or production Azure integrations.
