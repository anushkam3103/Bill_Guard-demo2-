# Collections & Pre-bill Validation - Stage 1

This project contains the reproducible Stage 1 synthetic-data generator and an
offline pre-bill validation API, plus an independent Stage 2
document-intelligence API. The pre-bill API reads the CSV datasets in
`data_improved/` by default and stores review state in a local SQLite database.
It does not send invoices or modify an external business system. Stage 2 calls Azure AI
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
python -m pip install -r requirements-stage2.txt
python -m uvicorn document_intelligence.api:app --host 127.0.0.1 --port 8001
```

The API requires the Azure environment variables documented in the Stage 2
guide. It is not required for Stage 1 data generation.

## Safety and scope

- Invoice IDs are unique. The intentional duplicate defect repeats an invoice
  number and contents under a different invoice ID.
- The generator creates draft source data only; it has no invoice-release or
  customer-messaging capability.
- Any later invoice-release workflow must require approval from a named human
  owner. The Stage 1 API records approval only for invoices that pass its
  checks; its downstream-delivery response is a mock.
- The output is synthetic and is not suitable for representing real customers.
