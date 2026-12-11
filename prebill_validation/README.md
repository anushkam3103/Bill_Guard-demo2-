# BillGuard

BillGuard is a synthetic-data MVP for Use Case 1: a pre-bill validation and receivables
collections agent. It checks invoices against purchase orders, shipments, acceptance
certificates, and contract terms; drafts fixes; prepares daily collections actions; and routes
every invoice release and customer message through an owner approval gate.

**Nothing in this project sends real email or releases an invoice.** The mock mailbox accepts
only `@example.test` recipients. The business-system adapter is read-only except for internal
drafts and approval records.

## What is here

- FastAPI service, review dashboard, SQLite development repository, and Docker image.
- Three bounded agent roles (pre-bill, collections, reply handling) coordinated through an
  orchestration service. ADK runtime support is an optional dependency; use `AGENT_MODE=adk`
  only after configuring the Azure OpenAI deployment and installing the `adk` extra.
- Repeatable synthetic generator: 15 customers, 300 purchase orders, 400 invoices, evidence,
  simulated replies, seeded defects, ground-truth labels, and a 20% held-out split.
- Approval-gated endpoints, audit events, stateful collections actions, model-output validation,
  evaluation metrics, focused tests, Bicep deployment starter, architecture, and ADR.

## Project layout

```text
app/
  agents/       Mock and optional ADK agent adapters
  domain/       Business models and validation rules
  evaluation/   Held-out evaluation runner
  services/     Workflow orchestration and persistence
  static/       Local review dashboard
data/
  generation/   Synthetic data generator
  generated/    Generated evidence, train/test data, and reports
  runtime/      Local SQLite database
docs/           Architecture, setup, and synthetic-data notes
infra/          Azure deployment starter
tests/          Workflow and data-generation tests
```

## Run the synthetic demo

Requires Python 3.11+.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m ensurepip --upgrade
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
python -m data.generation.generate --output data/generated
python -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000` for the local development review screen. This is a developer
preview only; it is not the final deployment requested in the brief, which must be hosted and
authenticated inside Parkar's Azure resource group.

`AGENT_MODE=mock` is the deterministic, offline demo adapter. It exercises the same workflow
and output validation without external model calls. `AGENT_MODE=adk` activates the Google
Agent Development Kit runner with LiteLLM's Azure OpenAI provider. Set
`AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_API_VERSION`, and
`AZURE_OPENAI_DEPLOYMENT` through a secret store/environment (never commit them). The model
must return structured JSON; invalid output is held for review.

## API

- `GET /api/health`
- `GET /api/dashboard`
- `GET /api/invoices?status=pending`
- `GET /api/invoices/{invoice_id}` — invoice with its linked purchase order, shipment, and acceptance record.
- `GET /api/invoices/{invoice_id}/documents/acceptance` — linked acceptance certificate PDF.
- `POST /api/invoices/{invoice_id}/check`
- `POST /api/invoices/{invoice_id}/correction-draft/comments` — add an audited reviewer comment without changing the suggestion.
- `POST /api/invoices/{invoice_id}/evidence` — attach a PDF with reviewer attestations and rerun validation.
- `GET /api/invoices/{invoice_id}/evidence/{document_id}` — view an attached reviewer PDF.
- `POST /api/invoices/{invoice_id}/approve-release` — owner approval required.
- `POST /api/collections/sweep` — prepares non-duplicative collection drafts.
- `GET /api/collections/drafts`
- `POST /api/collections/drafts/{draft_id}/approve-send` — owner approval required; mock
  delivery only.
- `POST /api/replies/process` — classify a simulated reply and update the customer's plan.
- `GET /api/audit`

For the first local synthetic demo, seed the database on startup. The dashboard has **Dashboard**,
**Invoices**, and **Approvals** sections for the pre-bill workflow. Open an invoice from **Invoices**
to review its invoice, purchase order, shipment, and certificate; **Validate invoice** shows the
comparison results and any flag reasons. Flagged and held invoices include an unsent mock next-step
suggestion; it does not change or release the invoice. Supported flagged discrepancies can also
produce a separate static correction suggestion. Reviewers can view it and add audited comments,
but cannot modify or apply it. Source documents load only after **Validate invoice** is selected.
Holds provide a PDF upload form, and only reviewer-attested evidence is considered on revalidation.
Nothing is sent or posted externally.
**Approvals** lists only passed invoices waiting for owner approval. API documentation is available
at `/docs`.

## Verification

```powershell
pytest
ruff check .
```

The evaluation command runs against the generated test partition:

```powershell
python -m app.evaluation.run
```

See [deployment guide](docs/deployment.md), [architecture](docs/architecture.md), and
[architecture decision record](docs/adr/0001-initial-architecture.md). Dataset split and
generation details are in [synthetic data notes](docs/synthetic-data.md).

## Before Azure deployment

The PDF requires all deployed components to stay inside the Parkar-provided resource group,
with sign-in, scheduled/event-triggered runs, tagging, cost tracking, and no laptop/localhost
dependency. The included Bicep is a starter and is not deployed. Deployment needs the actual
subscription/resource-group access, allowed Azure services, model deployment and budget,
identity/authentication approach, and approved public/private ingress configuration. Confirm
architecture and service availability with Ananya / AI Team before provisioning.

