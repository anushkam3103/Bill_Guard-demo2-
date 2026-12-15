# Collections & Pre-bill Validation - Stage 1

This project contains the reproducible Stage 1 synthetic-data generator and an
LLM-backed pre-bill validation API, plus an independent Stage 2
document-intelligence API. The pre-bill API reads the CSV datasets in
`data_improved/` by default and stores review state in a local SQLite database.
Validation logic is shared from `agents/prebill/` by the root API, integrated
backend, and Collections recheck flow. It does not send invoices or modify an
external business system. Stage 2 calls Azure AI
Document Intelligence and Azure Blob Storage only when configured and invoked;
it does not create Azure resources.

All generated customer and business information is fictional. The generator
uses a fixed seed (`20261125` by default), and does not connect to Azure SQL,
Azure Blob Storage, Google Cloud, or any other external service. Its default
defect distribution is 10 examples of each of the six defect types.

## Requirements

Python 3.10 or newer is recommended. Install the dependencies from the project
root:

```powershell
python -m pip install -r requirements.txt
```

## Stage 1: pre-bill validation API

Configure the shared LLM client before running invoice validation. The same
settings are used by the root API, integrated backend, and Collections agent:

```powershell
$env:LLM_ENDPOINT = "https://<provider-endpoint>/<chat-completions-path>"
$env:LLM_API_KEY = "<provider-api-key>"
$env:LLM_MODEL = "<model-or-deployment-name>" # optional for some providers
```

If these settings are missing or the model returns an invalid answer, the
invoice is saved as `needs_review` instead of being approved automatically.

Start the local API from the project root:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The application loads invoices, purchase orders, contract terms, shipment
records, and acceptance-certificate file availability from `data_improved/`.
It does not load the evaluation labels. Set `DATA_DIR` to `data` (or another
compatible dataset directory) to select a different dataset. Set
`DATABASE_PATH` to change the SQLite database location and
`APPROVAL_OWNER_EMAIL` to configure the human owner allowed to approve a
passed invoice.

Available endpoints:

- `GET /api/health` — local liveness check.
- `GET /api/invoices` — list invoices; optional `status` and `limit` filters.
- `POST /api/invoices/{invoice_id}/check` — run and persist pre-bill checks.
- `POST /api/invoices/{invoice_id}/approve-release` — record owner approval
  for an invoice that passed validation. The response represents a mock
  downstream delivery only.
- `GET /api/audit` — list recorded review and approval events.

Interactive API documentation is available at `http://127.0.0.1:8000/docs`.

## Integrated backend API

The expanded backend is available in `backend/` alongside the existing root
`app/` and `agents/collections/` work. It adds the versioned `/api/v1` business
API, API-key and optional Microsoft Entra authentication, database migrations,
and database connection configuration. Install its dependencies from the
project root:

```powershell
python -m pip install -r backend/requirements.txt
```

Set a local API key before starting the integrated backend; business routes
require it in the default `AUTH_MODE=api_key` mode:

```powershell
$env:BILLGUARD_API_KEY = "<long-random-local-key>"
python -m uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8000
```

The existing root application remains available with the command above this
section. The integrated API's endpoint contract, authentication behavior, and
examples are documented in [docs/backend_api.md](docs/backend_api.md). See
[backend/docs/entra_authentication.md](backend/docs/entra_authentication.md)
for Entra setup and [backend/docs/azure_sql_connection.md](backend/docs/azure_sql_connection.md)
for database connection configuration. A credential-free environment
template is provided at `.env.example`; do not commit a populated `.env`.

Run the integrated backend's local test suite from the project root:

```powershell
Push-Location backend
python -m unittest discover -s tests -v
Pop-Location
```

## Generate the dataset

```powershell
python scripts/generate_dataset.py --output-dir data_improved
```

The generator writes CSV files and PDF certificates to the selected directory,
runs its validation checks, and prints record counts and defect counts. There
are 400 baseline invoices plus one additional invoice row for each duplicate
invoice defect. It prints the number of unique defective invoices separately.
The default seed is `20261125`; choose another seed with `--seed`.

The generator will not overwrite a non-empty output directory. To preserve an
existing generated dataset, always choose a new destination.

```powershell
python scripts/generate_dataset.py --output-dir data_run_2 --seed 20261125
```

The default distribution is configurable by passing a JSON object or a path to
a JSON file. On PowerShell, use a JSON file to avoid command-line quote
escaping. Omitted defect labels have a count of zero:

```powershell
python scripts/generate_dataset.py --output-dir data_custom --defect-distribution docs\defect_distribution.example.json
```

Counts must be non-negative integers and category names must match the six
labels in the data dictionary. A price and quantity defect are intentionally
allowed to overlap on one invoice.

## Output layout

```text
data/
  customers.csv
  purchase_orders.csv
  purchase_order_lines.csv
  invoices.csv
  invoice_line_items.csv
  shipment_records.csv
  contracts.csv
  acceptance_certificates/
  evaluation/
    ground_truth_labels.csv
```

Ground-truth defect labels are stored only under `data/evaluation/`; they are
not included in agent-facing business CSVs. The data relationships and field
definitions are documented in [docs/data_dictionary.md](docs/data_dictionary.md).
The evaluation file records the affected field, expected correct value, and
actual incorrect value for every defect instance.

## Stage 2: document intelligence

The independent `document_intelligence` package extracts explicitly labelled
fields from acceptance-certificate and contract PDFs stored in Azure Blob
Storage. It returns field evidence and confidence scores and does not infer
missing values. Azure resource setup, environment variables, API usage, and
optional Azure AI Foundry guidance are in
[docs/stage2_document_intelligence.md](docs/stage2_document_intelligence.md).

Install the separate Stage 2 dependencies and run the local API from the
project root:

```powershell
python -m pip install -r backend/requirements-stage2.txt
python -m uvicorn --app-dir backend document_intelligence.api:app --host 127.0.0.1 --port 8001
```

The API requires the Azure environment variables documented in the Stage 2
guide. It is not required for Stage 1 data generation.

## Collections and reply workflow

The `agents.collections` package loads the generated collections CSVs, checks
replies, follows up expired promises, runs customer and regional assessments,
applies policy, and saves customer-message drafts for owner review. Generate or
refresh its input files from the project root with:

```powershell
python scripts/generate_collections_data.py
```

The runner requires an HTTPS `LLM_ENDPOINT`, `LLM_API_KEY`, and a
`COLLECTIONS_TEST_INBOX` value matching the contacts file (the default is the
non-delivering placeholder `billguard.test@example.com`). It reads
`released_invoices.csv` to exclude invoices held by pre-bill. A verified account
at least 60 days overdue is escalated by policy even if the model asks for no
action. Reminder, firm-reminder, and escalation messages are saved as pending
drafts; they are never sent by the runner. Disputes trigger a pre-bill recheck,
“already paid” replies are checked against the read-only payment file, and a
missed promise is cleared for account reassessment. Pending drafts can be read
with `DraftStore.list_pending()` and approved through `DraftStore`; a real
authenticated review screen is not part of this local workflow.

Run one sweep on demand:

```powershell
python -m scripts.run_collections_sweep --as-of-date 2026-05-10 --output reports\collections_sweep.json
```

For a daily run on Windows, create a Task Scheduler task that runs
`python -m scripts.run_collections_sweep --output reports\collections_sweep_latest.json`
with the repository as its working directory and the required environment
variables available to that task. The script runs once and exits; it does not
install or register an operating-system task itself.

Run the held-out evaluation (the runner receives customer IDs only, not labels):

```powershell
python -m scripts.evaluate_collections
```

The evaluation uses the customer-level test split, and writes
`reports\collections_evaluation_test.json`. Configure both
`LLM_PRICE_INPUT_PER_1K` and `LLM_PRICE_OUTPUT_PER_1K` to report cost per
invoice; otherwise cost remains explicitly unknown. The evaluation uses a
temporary database and does not alter the app's normal tracker or draft store.

`record_message_delivery()` is only a post-delivery callback for a separately
trusted sender; it records an approved action after delivery confirmation and
does not send anything itself. Before deployment, replace request-supplied
owner-email checks with a real authenticated principal. The current Stage 1
approval route still accepts the email in the request body and must not be
treated as secure owner authentication.

## Safety and scope

- Invoice IDs are unique. The intentional duplicate defect repeats an invoice
  number and contents under a different invoice ID.
- The generator creates draft source data only; it has no invoice-release or
  customer-messaging capability.
- Any later invoice-release workflow must require approval from a named human
  owner. The Stage 1 API records approval only for invoices that pass its
  checks; its downstream-delivery response is a mock.
- The output is synthetic and is not suitable for representing real customers.
