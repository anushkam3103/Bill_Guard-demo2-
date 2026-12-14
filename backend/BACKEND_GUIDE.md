# BillGuard AI Backend Guide

This guide describes the code that is actually present in this repository. It is not a proposed architecture. Where a feature is missing or incomplete, it is called out explicitly.

## 1. What kind of backend this is

BillGuard has two separate Python FastAPI applications:

1. **Stage 1 business API** in `app/main.py`
   - Manages customers, purchase orders, invoices, payments, collection activities, approvals, and audit events.
   - Defaults to a local SQLite database.
   - Uses an Azure AI Foundry/OpenAI-compatible model for invoice calculation and validation.

2. **Stage 2 document extraction API** in `document_intelligence/api.py`
   - Reads PDFs already stored in Azure Blob Storage.
   - Uses Azure AI Document Intelligence to extract fields from acceptance certificates or contracts.
   - Is independent of the Stage 1 API; they are not connected by code in this repository.

Both applications are run from the project root, but they use different import roots and ports.

## 2. Complete relevant folder structure

```text
BillGuard Ai/
|-- README.md
|-- backend/
|   |-- requirements.txt
|   |-- requirements-stage2.txt
|   |-- BACKEND_GUIDE.md
|   |-- app/
|   |   |-- __init__.py
|   |   |-- config.py
|   |   |-- main.py
|   |   |-- schemas.py
|   |   |-- agents/
|   |   |   |-- __init__.py
|   |   |   `-- prebill_agent.py
|   |   |-- auth/
|   |   |   |-- __init__.py
|   |   |   |-- dependencies.py
|   |   |   |-- entra.py
|   |   |   |-- principal.py
|   |   |   `-- settings.py
|   |   |-- database/
|   |   |   |-- __init__.py
|   |   |   |-- config.py
|   |   |   |-- connection.py
|   |   |   `-- migrations/
|   |   |       |-- 001_backend_entities.sql
|   |   |       `-- 002_invoice_currency.sql
|   |   |-- domain/
|   |   |   |-- __init__.py
|   |   |   |-- models.py
|   |   |   `-- validators.py
|   |   `-- services/
|   |       |-- __init__.py
|   |       |-- orchestrator.py
|   |       `-- repository.py
|   |-- document_intelligence/
|   |   |-- __init__.py
|   |   |-- api.py
|   |   |-- config.py
|   |   |-- extraction.py
|   |   `-- models.py
|   |-- docs/
|   |   |-- azure_sql_connection.md
|   |   `-- entra_authentication.md
|   |-- scripts/
|   |   `-- check_azure_sql_connection.py
|   `-- tests/
|       |-- test_azure_certificate_extraction.py
|       |-- test_azure_sql_connection_check.py
|       |-- test_backend_api.py
|       |-- test_database_config.py
|       |-- test_document_intelligence_api.py
|       |-- test_entra_auth.py
|       |-- test_foundry_config.py
|       `-- test_prebill_integration.py
|-- data_improved/
|   |-- customers.csv
|   |-- contracts.csv
|   |-- invoices.csv
|   |-- invoice_line_items.csv
|   |-- purchase_orders.csv
|   |-- purchase_order_lines.csv
|   |-- shipment_records.csv
|   `-- acceptance_certificates/
|-- docs/
|   |-- backend_api.md
|   |-- data_dictionary.md
|   `-- stage2_document_intelligence.md
|-- scripts/
|   `-- generate_dataset.py
`-- output/
    `-- extracted_certificates/
```

Folders named `__pycache__` and compiled `.pyc` files may also exist, but they are generated Python cache data rather than source code.

## 3. Important files and responsibilities

### Application entry point and API routes

#### `backend/app/main.py`

This is the main Stage 1 FastAPI application. It creates the FastAPI object, authentication context, repository, and orchestrator.

```python
repo = repository or Repository()
prebill_orchestrator = orchestrator or PrebillOrchestrator(repo)
application.state.repository = repo
application.state.orchestrator = prebill_orchestrator
app = create_app()
```

Important route groups include:

- `POST /api/v1/invoices` - create an invoice from JSON.
- `POST /api/v1/invoices/{invoice_id}/validate` - run the pre-bill agent.
- `GET /api/v1/invoices/{invoice_id}/validation` - read the latest validation.
- `POST /api/v1/invoices/{invoice_id}/approvals` - release a passed invoice.
- Customer, purchase-order, payment, collection, and audit routes.

There are compatibility routes under `/api/...` and versioned routes under `/api/v1/...`. New clients should use `/api/v1`.

#### `backend/app/schemas.py`

Pydantic request and response models validate API input and shape responses. For example, `InvoiceCreate` requires an existing customer and purchase order and prevents a due date before the invoice date.

```python
class InvoiceCreate(BaseModel):
    invoice_id: str
    customer_id: str
    po_number: str
    lines: list[InvoiceLineInput] = Field(min_length=1)

    @model_validator(mode="after")
    def due_date_must_not_precede_invoice_date(self) -> "InvoiceCreate":
        if self.due_date < self.invoice_date:
            raise ValueError("due_date must be on or after invoice_date.")
        return self
```

Pydantic also validates decimal amounts, currency codes, timezone-bearing dates, and allowed collection statuses.

### Configuration

#### `backend/app/config.py`

Loads shared paths and Azure AI Foundry settings:

- `DATA_DIR`
- `DATABASE_PATH`
- `APPROVAL_OWNER_EMAIL`
- `BILLGUARD_API_KEY`
- `AZURE_AI_FOUNDRY_ENDPOINT`
- `AZURE_AI_FOUNDRY_KEY`
- `AZURE_AI_FOUNDRY_DEPLOYMENT`
- `AZURE_AI_FOUNDRY_API_VERSION`

The Foundry settings are loaded when `get_foundry_settings()` is called, with process environment variables taking precedence over `.env`.

#### `backend/document_intelligence/config.py`

Loads Azure Blob and Azure AI Document Intelligence variables:

- `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT`
- `AZURE_DOCUMENT_INTELLIGENCE_KEY`
- `AZURE_STORAGE_CONNECTION_STRING`
- `AZURE_STORAGE_CONTAINER`

#### `backend/requirements.txt`

Defines Stage 1 dependencies including FastAPI, Pydantic, Uvicorn, OpenAI/Azure client support, SQLite support through Python, JWT support, SQL Server packages, and dotenv.

#### `backend/requirements-stage2.txt`

Defines separate Stage 2 dependencies: Azure Document Intelligence, Azure Blob Storage, FastAPI, Pydantic, dotenv, Uvicorn, and HTTPX.

### Database layer

#### `backend/app/services/repository.py`

This is the main data-access and persistence layer. It is used by API route functions through FastAPI dependency injection. It:

- Creates tables and applies migrations.
- Seeds SQLite from CSV files at startup.
- Creates, reads, updates, and validates business records.
- Stores invoice validation history.
- Creates approval and audit records.
- Rolls database writes and audit records back together when an operation fails.

For example, `create_invoice()` verifies that the customer and PO exist and that they belong together:

```python
po = conn.execute(
    "SELECT customer_id FROM purchase_orders WHERE po_number=?",
    (invoice["po_number"],),
).fetchone()
if po["customer_id"] != invoice["customer_id"]:
    raise ValueError("Invoice customer must match the purchase order customer.")
```

#### `backend/app/database/config.py`

Reads `DATABASE_PROVIDER`, `DATABASE_PATH`, and Azure SQL settings. SQLite is the default. It defines `DatabaseProvider.SQLITE` and `DatabaseProvider.SQLSERVER`.

#### `backend/app/database/connection.py`

Creates SQLite or SQL Server DB-API connections.

- SQLite: opens `sqlite3`, enables foreign keys, and uses a row factory.
- SQL Server: creates an encrypted `mssql-python` connection for managed identity or interactive Microsoft Entra authentication.

Example:

```python
connection = sqlite3.connect(path, timeout=30)
connection.row_factory = sqlite3.Row
connection.execute("PRAGMA foreign_keys = ON")
```

#### `backend/app/database/migrations/001_backend_entities.sql`

Creates customers, payments, collection activities, approvals, validation results, indexes, and supporting structures.

#### `backend/app/database/migrations/002_invoice_currency.sql`

Adds the `currency` column to the invoice table.

The SQL Server connection check exists, but the actual `Repository` deliberately rejects SQL Server:

```python
if settings.provider is not DatabaseProvider.SQLITE:
    raise DatabaseConfigurationError(
        "SQL Server connections are available, but Repository query support "
        "is not included until the next implementation phase."
    )
```

### Domain models and business rules

#### `backend/app/domain/models.py`

Contains Pydantic domain objects used inside validation:

- `InvoiceLine`
- `InvoiceEvidence`
- `Variance`
- `PrebillResult`
- `ApprovalRequest`

`PrebillResult` is the normalized structure returned by the agent and stored in the database.

#### `backend/app/domain/validators.py`

Contains `validate_prebill_output()`. Its current implementation sets `independently_verified` to `False` and forces a missing acceptance certificate to produce a high-severity `flagged` decision.

### Orchestration and AI validation

#### `backend/app/services/orchestrator.py`

Coordinates validation:

```python
record = self.repository.get_invoice(invoice_id)
result = self.agent.run(record).model_dump(mode="json")
self.repository.save_prebill(invoice_id, result)
return result
```

It first checks that the invoice exists and is not released, then asks the agent to validate it, and finally saves the result.

#### `backend/app/agents/prebill_agent.py`

This is the Stage 1 AI/business validation agent. `PrebillAgent.run()`:

1. Builds `InvoiceEvidence` from the repository record.
2. Matches invoice lines to purchase-order lines by `po_line_id`, or by normalized description.
3. Sends quantities, prices, tax amounts, freight, and totals to Azure AI Foundry.
4. Validates the model JSON response against private Pydantic models.
5. Adds local variance objects for unmatched lines, freight, payment terms, acceptance, shipment, duplicates, and totals.
6. Sets `decision` to `passed` or `flagged`.
7. Calls `validate_prebill_output()`.

The Azure client is lazy and cached:

```python
@lru_cache(maxsize=1)
def _azure_openai_client() -> tuple[AzureOpenAI, str]:
    settings = get_foundry_settings()
    client = AzureOpenAI(
        azure_endpoint=settings.endpoint,
        api_key=settings.api_key,
        api_version=settings.api_version,
        timeout=30.0,
    )
    return client, settings.deployment
```

The model's response is used directly for monetary calculations. Python currently does not independently recalculate or verify the returned arithmetic.

### Authentication and authorization

#### `backend/app/auth/settings.py`

Defines API-key mode and Microsoft Entra mode. It reads `AUTH_MODE`, tenant and client settings, and role/scope mappings.

#### `backend/app/auth/dependencies.py`

FastAPI dependencies:

- `authenticated_principal()` authenticates without checking a capability.
- `require_capability()` authenticates and checks `read`, `write`, or `approve`.
- API-key mode compares `X-API-Key` using `hmac.compare_digest`.
- Entra mode ignores `X-API-Key` and validates a bearer token.

#### `backend/app/auth/entra.py`

Validates Microsoft Entra access tokens: signature, issuer, tenant, audience, required time claims, and object ID. It retrieves signing keys from the configured JWKS endpoint and maps role/scope claims to `Principal.capabilities`.

#### `backend/app/auth/principal.py`

Defines `Capability` values and the `Principal` identity. API-key mode receives every capability. Entra user and app principals receive capabilities from configured role/scope values.

### Stage 2 document extraction

#### `backend/document_intelligence/api.py`

Defines a second FastAPI app with:

- `GET /health`
- `POST /documents/analyze`
- `POST /documents/test-extraction`

The endpoint takes a blob name and document type, not a local uploaded file:

```python
class AnalyzeDocumentRequest(BaseModel):
    blob_name: str
    document_type: Literal["acceptance_certificate", "contract"]
```

#### `backend/document_intelligence/extraction.py`

`AzureDocumentExtractor` downloads a PDF from Azure Blob Storage, sends it to Azure AI Document Intelligence, parses OCR lines, extracts requested fields with regular expressions, and returns evidence and confidence values.

The customer name is matched against `data_improved/customers.csv`; it is accepted only if exactly one normalized customer ID matches.

#### `backend/document_intelligence/models.py`

Defines extraction request/response Pydantic models and field statuses: `extracted`, `missing`, `unreadable`, or `not_applicable`.

### Database and Azure diagnostics

#### `backend/scripts/check_azure_sql_connection.py`

Runs a standalone Azure SQL connectivity check. It does not create tables or seed the Repository. It requires `DATABASE_PROVIDER=sqlserver` and executes `SELECT 1`.

## 4. How startup works

### Stage 1 startup

Command:

```powershell
python -m uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8000
```

Actual execution order:

1. Python imports `app.main`.
2. `app = create_app()` creates the global FastAPI application.
3. `create_app()` creates `Repository()` and `PrebillOrchestrator(repo)`.
4. `Repository()` reads database settings and initializes SQLite tables and migrations.
5. `AuthSettings.from_environment()` chooses API-key or Entra mode.
6. FastAPI's `lifespan` runs. When the Repository was created by `create_app()`, it calls `repo.seed_from_files(DATA_DIR)`.
7. `seed_from_files()` loads `data_improved/customers.csv`, POs, PO lines, invoices, invoice lines, shipments, contracts, and acceptance-certificate file records.
8. The API is ready. A browser can open `/docs` for the OpenAPI UI.

No SQL Server Repository is used at startup. `Repository` rejects SQL Server during construction.

### Stage 2 startup

Command:

```powershell
python -m uvicorn --app-dir backend document_intelligence.api:app --host 127.0.0.1 --port 8001
```

1. Python imports `document_intelligence.api`.
2. The module creates a FastAPI application named `app`.
3. Azure settings are not loaded at startup. They are loaded only when `/documents/analyze` or `/documents/test-extraction` is called.
4. Missing Azure settings return HTTP `503`.

## 5. Actual invoice "upload" flow

There is no multipart invoice-PDF upload endpoint in the Stage 1 API.

The actual implemented flow is:

```text
Client JSON
  -> POST /api/v1/invoices
  -> app.main.create_invoice()
  -> app.main route validates InvoiceCreate
  -> Repository.create_invoice()
  -> SQLite invoices and audit_events tables
```

Then validation is a separate step:

```text
POST /api/v1/invoices/{invoice_id}/validate
  -> app.auth.dependencies.require_capability(WRITE)
  -> app.main.validate_invoice()
  -> PrebillOrchestrator.check_invoice()
  -> Repository.get_invoice()
  -> Repository.get_invoice_review_status()
  -> PrebillAgent.run(record)
  -> Azure AI Foundry calculation
  -> validate_prebill_output()
  -> Repository.save_prebill()
  -> SQLite invoice_reviews and validation_results tables
```

For example, the route function calls the orchestrator:

```python
@versioned_write.post("/invoices/{invoice_id}/validate")
def validate_invoice(
    invoice_id: str,
    _: Principal = Depends(WRITE),
    agent: PrebillOrchestrator = Depends(_orchestrator),
):
    return agent.check_invoice(invoice_id)
```

Inside `PrebillOrchestrator.check_invoice()`:

```python
record = self.repository.get_invoice(invoice_id)
result = self.agent.run(record).model_dump(mode="json")
self.repository.save_prebill(invoice_id, result)
return result
```

### Step-by-step Stage 1 flow

1. A client sends a write request with `X-API-Key` in API-key mode or a Bearer token in Entra mode.
2. FastAPI runs `require_capability(WRITE)`.
3. `_authenticate()` verifies the key or token and creates a `Principal`.
4. `create_invoice()` receives an `InvoiceCreate` Pydantic object.
5. `Repository.create_invoice()` checks the customer, PO, and customer/PO relationship.
6. The invoice and its lines are written to SQLite; an `invoice_created` audit event is written in the same transaction.
7. `POST /api/v1/invoices/{invoice_id}/validate` calls `PrebillOrchestrator.check_invoice()`.
8. `Repository.get_invoice()` joins the invoice with PO, shipment, acceptance, total PO quantities, and duplicate labels.
9. `PrebillAgent.run()` creates evidence and sends matched monetary data to Azure AI Foundry.
10. The agent validates the returned JSON and builds variances.
11. `Repository.save_prebill()` updates `invoice_reviews` and appends a row to `validation_results`.
12. `GET /api/v1/invoices/{invoice_id}/validation` reads the latest saved result.

### Approval flow

After a `passed` result:

```text
POST /api/v1/invoices/{invoice_id}/approvals
  -> require_capability(APPROVE)
  -> _approval_owner(...)
  -> Repository.approve_invoice(...)
  -> invoice_reviews.status becomes "released"
  -> approval row and audit event are stored
  -> API returns a mock release response
```

Only passed invoices can be approved. The downstream delivery is a mock value named `"mock_business_system"`; it does not send anything to a real business system.

## 6. Actual Stage 2 PDF flow

The Stage 2 API does not receive PDF bytes from the client. A PDF must already exist in Azure Blob Storage.

```text
POST /documents/analyze
  -> AnalyzeDocumentRequest(blob_name, document_type)
  -> AzureSettings.from_environment()
  -> AzureDocumentExtractor(settings)
  -> BlobServiceClient.download_blob()
  -> Azure AI Document Intelligence begin_analyze_document()
  -> OCR text and confidence extraction
  -> customer CSV lookup for acceptance certificates
  -> DocumentAnalysisResponse
```

The supported document types are acceptance certificates and contracts. The document intelligence API does not:

- Create an invoice.
- Update an invoice.
- Write extracted fields into the Stage 1 SQLite database.
- Connect to `app.main.app`.
- Accept a PDF upload in the HTTP request body.

## 7. Data dependencies

### Generated CSV seed data

At startup, `Repository.seed_from_files()` reads these files from `DATA_DIR`:

- `customers.csv`
- `contracts.csv`
- `purchase_orders.csv`
- `purchase_order_lines.csv`
- `invoices.csv`
- `invoice_line_items.csv`
- `shipment_records.csv`
- acceptance certificate files

`data/evaluation/` ground-truth labels are not loaded by the API.

### Database tables

The repository creates and uses:

- `purchase_orders`
- `invoices`
- `shipments`
- `acceptances`
- `invoice_reviews`
- `audit_events`
- `customers`
- `payments`
- `collection_activities`
- `approvals`
- `validation_results`
- `schema_migrations`

The schema migrations also create a customer table and supporting invoice indexes.

## 8. Test coverage

The `backend/tests/` folder verifies several boundaries:

- Backend route behavior and invoice validation.
- Entra authentication and capability mapping.
- Azure SQL settings and connection behavior.
- Document Intelligence models and API behavior.
- Acceptance-certificate extraction, including live opt-in tests.
- Foundry configuration.
- Pre-bill integration and split-invoice quantity handling.

Tests use mocks or TestClient in many places. The test suite does not prove live Azure Foundry, live Azure Blob, live Document Intelligence, or live Entra key retrieval.

## 9. What is missing or not implemented

The following features should not be assumed:

- **No invoice PDF upload endpoint:** the Stage 1 API accepts JSON through `POST /api/v1/invoices`; it does not parse a PDF.
- **No direct connection between document extraction and Stage 1:** `document_intelligence.api` and `app.main` are separate apps.
- **No Azure Blob upload endpoint:** Stage 2 analyzes a blob name and requires the PDF to already be uploaded.
- **No invoice document extraction for invoice PDFs:** Stage 2 supports only `acceptance_certificate` and `contract`.
- **No SQL Server Repository support:** Azure SQL connection setup works as a standalone connection check, but the API Repository only supports SQLite.
- **No invoice update or delete API:** the documented code exposes invoice creation and reads only.
- **No real downstream release:** approval is a database state change with a mock delivery response.
- **No independent calculation verification:** `validate_prebill_output()` is currently limited and does not independently recalculate the Azure model.
- **No Google ADK orchestration implementation:** the backend does not contain ADK agents or orchestrator code.
- **No MCP server/tool protocol:** the backend exposes FastAPI HTTP routes, not MCP tools.
- **No live Azure/Entra verification in this repository:** live Azure connectivity and live tenant signing-key retrieval are environment-dependent and require separate testing.
- **No public invoice file-storage API:** acceptance certificate paths are seeded from local files or identified from Azure blob records for Stage 2, but they are not uploaded through the Stage 1 API.

## 10. Beginner mental model

Think of the Stage 1 backend as a four-layer application:

```text
HTTP API: app/main.py
    |
    +-- validates requests: app/schemas.py
    |
    +-- authenticates: app/auth/*
    |
    +-- validates invoices: app/services/orchestrator.py
    |                        app/agents/prebill_agent.py
    |
    +-- persists data: app/services/repository.py
                       app/database/*
```

Think of Stage 2 as another small application:

```text
HTTP API: document_intelligence/api.py
    |
    +-- validates blob_name/document_type
    |
    +-- downloads PDF from Azure Blob
    |
    +-- extracts text using Azure Document Intelligence
    |
    +-- returns typed fields and confidence
```
