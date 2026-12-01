# BillGuard — Collections & Pre-bill Validation

BillGuard is an AI-assisted order-to-cash project for validating invoices before release and
supporting collections after release. This repository is being delivered in stages. The
`stage-1-prebill-validation` branch contains the current runnable implementation; Stage 2 and
production integrations are documented here as planned work, not as live features.

## Project status

### Stage 1 — Pre-bill validation (implemented)

- Compare invoice line descriptions, quantities, and prices with purchase-order evidence.
- Check invoice totals, applicable freight, payment terms, shipment records, and signed
  acceptance evidence.
- Independently recompute financial variances with Python rules; failed calculations are
  flagged for review.
- Save review results and audit events in a local SQLite database.
- Require owner approval before releasing a passed invoice. Delivery is mocked locally.

### Stage 2 — Collections intelligence (planned next)

- Run a daily collections sweep and calculate overdue days, ageing buckets, and a DSO measure.
- Prioritize accounts, recommend a next action, and prepare reminder drafts for owner approval.
- Process customer replies, including disputes and promises to pay.

## Architecture

For the current Stage 1 branch, the local flow is:

```text
Synthetic business evidence
  -> FastAPI
  -> Stage 1 pre-bill agent
  -> independent Python calculation checks
  -> SQLite review state and audit events
  -> owner approval before mock release
```

The local agent is deterministic and offline. Google ADK/Azure AI Foundry, document extraction,
production identity, and external business-system or email integrations are not connected.

## Synthetic data

The deterministic generator creates fictional purchase orders, invoices, shipments, acceptance
certificates, contract data, and customer replies. It produces 400 invoices split into 320
training and 80 held-out test cases. The application seeds only training invoices; test labels
are kept separate for evaluation. Generated content contains no production customer data.

## Run the Stage 1 demo

Requires Python 3.11 or newer. From a PowerShell terminal:

```powershell
git clone --branch stage-1-prebill-validation --single-branch https://github.com/anushkam3103/Bill_Guard-demo2-.git BillGuard
Set-Location BillGuard
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m data.generation.generate --output data/generated
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` to use the API.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Check local service status |
| `GET /api/invoices` | List seeded training invoices |
| `POST /api/invoices/{invoice_id}/check` | Run Stage 1 checks |
| `POST /api/invoices/{invoice_id}/approve-release` | Approve a passed invoice |
| `GET /api/audit` | View pre-bill and approval events |

`INVOICE-00041` is a clean example. For a seeded defect, find an invoice ID using:

```powershell
Import-Csv .\data\generated\train\labels.csv |
  Where-Object { $_.defect_label -eq "price_mismatch" } |
  Select-Object -First 1 -ExpandProperty invoice_id
```

Run `/check` on the clean example and a defect example. The clean invoice should pass; the
defect should be flagged. Only passed invoices can be approved. The demo owner is
`owner@example.test`; this email check is not production authentication.

## Verify

```powershell
pytest
ruff check .
```

The Stage 1 tests cover seeded clean/defect invoices, independently verified variance amounts,
and the release approval gate.

## Repository layout

```text
app/
  agents/       Stage 1 pre-bill agent
  domain/       Invoice models and independent validators
  services/     Stage 1 orchestration and SQLite persistence
data/
  generation/   Synthetic data generator
  generated/    Local generated records and evidence (not committed)
  runtime/      Local SQLite database (not committed)
tests/          Stage 1 workflow tests
```

## Production work still required

- Confirm Parkar Azure resource-group access, approved services, region, budget, and ingress.
- Configure the approved Azure AI Foundry/Azure OpenAI deployment and ADK integration.
- Add Entra ID authentication and server-verified owner authorization.
- Replace local SQLite and mock release with approved persistent storage and business-system
  integrations.
- Configure document processing, evidence storage, scheduled triggers, monitoring, and security
  controls before handling real invoices.

No Azure resources have been provisioned, and the local demo must not be used with production
customer data.
