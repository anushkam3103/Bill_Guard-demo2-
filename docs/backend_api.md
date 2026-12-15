# Backend API contract

The backend exposes a versioned REST API under `/api/v1`. Interactive
OpenAPI documentation is available at `/docs`.

## Authentication

The default `AUTH_MODE=api_key` requires the `X-API-Key` header. Configure
`BILLGUARD_API_KEY` in the server process environment before startup. The
health endpoints `/api/health` and `/api/v1/health` are public. If the key is
not configured, business routes return `503`; a missing or incorrect key
returns `401`.

An opt-in `AUTH_MODE=entra` mode accepts verified Microsoft Entra bearer access
tokens and authorizes `read`, `write`, and `approve` capabilities from
configured roles/scopes. It fails startup if required identity or capability
configuration is missing. In this mode, the API key is ignored, and invoice
approval identity comes from the verified user token. See
[the Entra authentication guide](../backend/docs/entra_authentication.md).

API-key mode remains intended for local development. Entra token validation has
automated tests but has not been verified against a live company tenant.

## Pagination

List routes accept `limit` (default `100`, range `1`–`500`) and `offset`
(default `0`, minimum `0`). Filter parameters are noted below. A paginated
response has this shape:

```json
{
  "items": [],
  "limit": 100,
  "offset": 0,
  "count": 0
}
```

`count` is the number of items on this page, not the total number of matching
records.

## Error response

Versioned API errors use a consistent envelope:

```json
{
  "error": {
    "code": "not_found",
    "message": "Invoice not found."
  }
}
```

Request validation failures return `422` and include a `details` array.
Expected status codes are `201` for successful creates, `401` for missing or
invalid API keys, `403` for forbidden approval, `404` for missing records,
`409` for conflicts, `422` for invalid input or validation execution errors,
and `503` when API-key configuration is missing.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/health` | Health check; no key required |
| `GET` | `/api/v1/me` | Return the authenticated principal and effective capabilities |
| `GET` | `/api/v1/customers` | List seeded customers |
| `GET` | `/api/v1/customers/{customer_id}` | Get customer details |
| `POST` | `/api/v1/customers` | Create a customer |
| `PUT` | `/api/v1/customers/{customer_id}` | Replace customer profile fields |
| `GET` | `/api/v1/purchase-orders` | List POs; optional `customer_id` filter |
| `GET` | `/api/v1/purchase-orders/{po_number}` | Get PO and lines |
| `POST` | `/api/v1/purchase-orders` | Create a PO for an existing customer |
| `PUT` | `/api/v1/purchase-orders/{po_number}` | Replace a PO; blocked once an invoice references it |
| `GET` | `/api/v1/invoices` | List invoices; optional `status` filter |
| `POST` | `/api/v1/invoices` | Create invoice against an existing customer and PO |
| `GET` | `/api/v1/invoices/{invoice_id}` | Get invoice with related PO, shipment, and acceptance evidence |
| `POST` | `/api/v1/invoices/{invoice_id}/validate` | Run and persist pre-bill validation; released invoices return `409` |
| `GET` | `/api/v1/invoices/{invoice_id}/validation` | Get the latest validation result |
| `GET` | `/api/v1/payments` | List payments; optional `invoice_id` filter |
| `POST` | `/api/v1/payments` | Record a payment |
| `GET` | `/api/v1/payments/{payment_id}` | Get payment details |
| `GET` | `/api/v1/collections` | List collection activities; optional `invoice_id` filter |
| `POST` | `/api/v1/collections` | Record a collection activity |
| `GET` | `/api/v1/collections/{activity_id}` | Get collection activity details |
| `PATCH` | `/api/v1/collections/{activity_id}` | Update collection status, schedule, outcome, or notes |
| `GET` | `/api/v1/approvals` | List approval records; optional `invoice_id` filter |
| `POST` | `/api/v1/invoices/{invoice_id}/approvals` | Approve a passed invoice for mock release |
| `GET` | `/api/v1/audit` | List audit events |

Only passed invoices can be approved. A successful approval marks the invoice
released; attempts to approve it again return `409` without adding another
approval. Released invoices cannot be revalidated through the normal validation
routes; those requests return `409` and do not create another validation
result. Payments and approvals are append-only audit-sensitive records. Customer
profiles and unbilled purchase orders can be created or updated; a PO update is
rejected after an invoice references it. Invoice create is available, while
invoice update/delete remains unsupported to preserve a clear correction and
audit history. Collection activities can be updated as they progress.

## Examples

PowerShell header setup:

```powershell
$headers = @{ "X-API-Key" = $env:BILLGUARD_API_KEY }
Invoke-RestMethod -Headers $headers `
  "http://127.0.0.1:8000/api/v1/customers?limit=2"
```

Record a payment:

```powershell
$body = @{
  invoice_id = "INV-0001"
  amount = "125.50"
  currency = "INR"
  paid_at = "2026-12-09T10:00:00Z"
  method = "bank_transfer"
  reference = "PAY-001"
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Headers $headers `
  -ContentType "application/json" -Body $body `
  "http://127.0.0.1:8000/api/v1/payments"
```

The OpenAPI schema at `/openapi.json` is the machine-readable contract.

Representative success response for `GET /api/v1/invoices/INV-0001/validation`:

```json
{
  "validation_id": "generated-id",
  "invoice_id": "INV-0001",
  "decision": "passed",
  "result": {
    "calculated_total": "33510.40",
    "independently_verified": false,
    "variances": []
  },
  "created_at": "2026-12-09T10:00:00+00:00"
}
```

Approval request example:

```json
{
  "invoice_id": "INV-0001",
  "owner_email": "owner@example.test",
  "note": "Reviewed"
}
```

The approval response includes `approval_id`, `invoice_id`, `owner_email`,
`note`, and `created_at`. Only invoices with a persisted `passed` validation
result can be approved.

## Team integration boundary

Persons 2–5 and the frontend should call the versioned HTTP API and use its
request/response schemas. They should not import `Repository`, issue SQL, or
write to the SQLite or SQL Server database directly.

| Consumer | Available interface today | Known limitation |
|---|---|---|
| Person 2 — Pre-Bill validation | `POST /api/v1/invoices/{invoice_id}/validate`; read the result with `GET /api/v1/invoices/{invoice_id}/validation` | Validation uses the shared implementation in `agents/prebill/`. The API does not expose internal agent modules as a contract. |
| Person 3 — Collections | `GET/POST /api/v1/collections`, `GET/PATCH /api/v1/collections/{activity_id}`, plus invoice and payment reads | No dedicated overdue-invoice, outstanding-balance, or collection-summary endpoint is currently defined. Agree its schema and semantics before adding one. |
| Person 4 — ADK orchestration | Call the same versioned invoice, validation, and collection APIs over HTTP | The backend does not contain Google ADK orchestration. Agree the caller identity and required `read`/`write` capability with the identity team. |
| Person 5 — MCP tools / Azure Foundry | Use the documented REST API for business records and validation | This backend does not expose an MCP server/tool protocol. MCP tool names and payloads need a separate team contract; do not treat internal Python methods as that contract. |
| Frontend | Use `/api/v1`, the request examples below, and runtime `/openapi.json` | Configure the agreed production Entra client and roles before deployment; API-key mode is intended for local development. |

`AUTH_MODE=api_key` remains the default local mode. With `AUTH_MODE=entra`,
send a verified bearer access token; `read`, `write`, and `approve` capabilities
are mapped from configured Entra roles/scopes. `/api/v1/me` reports the
verified principal and its effective capabilities. See the
[Entra guide](../backend/docs/entra_authentication.md) for identity-team setup.

## Persistence and migrations

SQLite remains the local database. SQL migrations live in
`app/database/migrations/` and are applied once during repository
initialization, with applied versions recorded in `schema_migrations`. Each
repository operation uses its own transaction; writes and their audit records
commit or roll back together. The demo CSV seeder is idempotent for customer
records and does not overwrite existing invoices.

SQL Server Repository support and SQL Server migrations are not yet implemented.
Do not point the business API at SQL Server or run migrations until those pieces
and the pending schema decisions are complete.
