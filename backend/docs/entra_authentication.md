# Microsoft Entra ID authentication

`AUTH_MODE=entra` makes the API accept only Microsoft Entra ID access tokens.
The default, `AUTH_MODE=api_key`, is the existing shared-key development mode
and does not identify users.

> **Status.** Token validation is covered by tests that sign tokens with a
> throw-away key and check every rule below. It has **not** been run against a
> real tenant: fetching Microsoft's signing keys from the live endpoint is
> untested. Test with a real token in a non-production environment first.

## What is checked on every request

Signature (RS256 only, using the tenant's published key; `alg: none` and
HMAC-with-public-key forgeries are rejected) · issuer · tenant (`tid`) ·
audience · `exp`, `nbf`, `iat` required and valid (default 60 s clock skew) ·
ID tokens (they carry a `nonce`) rejected · `oid` present. Roles and scopes are
read **only** from the verified token. `X-API-Key` and any e-mail in the
request body are never used as identity. A failure returns a generic `401`;
the exact reason is logged server-side without the token.

## What is company-specific (you must obtain these)

Nothing below is guessed. See [pending_decisions.md](../../docs/pending_decisions.md).

| Variable | What it is | Where to get it |
| --- | --- | --- |
| `ENTRA_TENANT_ID` | Directory (tenant) ID, a GUID | Entra admin center → Overview, or your identity team |
| `ENTRA_API_CLIENT_ID` | Client ID of the app registration that **represents this API** | Identity team (they create the registration and expose the API) |
| `ENTRA_ROLES_READ` / `_WRITE` / `_APPROVE` | The app-role **values** (the `roles` claim) your company assigns for each capability | Identity team defines app roles and assigns users/groups |
| `ENTRA_SCOPES_*` | Optional: delegated scope names (`scp` claim) instead of / as well as roles | Identity team. Prefer roles for write/approve: a scope only says an app was consented to, not that the user may approve. |
| `ENTRA_AUDIENCES` | Optional override. Default accepts the client ID and `api://<client-id>` | Check the registration's *Application ID URI* and token version |
| `ENTRA_ISSUERS` | Optional override. Default accepts the v2.0 and v1.0 issuers of your tenant | Only for sovereign clouds or special setups |

A capability with no configured role/scope is denied to everyone (fail
closed). If none are configured at all, the app refuses to start.

## Capabilities

| Capability | Grants |
| --- | --- |
| `read` | All `GET` routes |
| `write` | Create/update customers, POs, invoices, payments, collections; run validation |
| `approve` | Approve an invoice for release (human users only) |

Approval records the **verified user** as approver. `owner_email` in the body
is optional and, if present, must match the token's own username/e-mail
(case-insensitive) or the call returns `403`. Application tokens (no signed-in
user) cannot approve. Audit events store `user:<name> [oid:<object-id>]` or
`app:<client-id> [oid:<object-id>]`.

## Set it up (PowerShell)

1. Ask the identity team for the values above (approved channel; no secrets are
   involved, but do not guess role names).
2. Set them for your session or in the hosting configuration:

```powershell
$env:AUTH_MODE            = "entra"
$env:ENTRA_TENANT_ID      = "<tenant-guid>"
$env:ENTRA_API_CLIENT_ID  = "<api-client-guid>"
$env:ENTRA_ROLES_READ     = "<read-role-value>"
$env:ENTRA_ROLES_WRITE    = "<write-role-value>"
$env:ENTRA_ROLES_APPROVE  = "<approve-role-value>"
python -m uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8000
```

3. Obtain a token for the API through your approved sign-in flow (the frontend,
   or `az account get-access-token --scope api://<api-client-guid>/.default`
   if your tenant allows it) and check who the API thinks you are:

```powershell
$headers = @{ Authorization = "Bearer $token" }
Invoke-RestMethod -Headers $headers http://127.0.0.1:8000/api/v1/me
```

`/api/v1/me` shows `kind`, `identity`, `roles`, `scopes` and the resulting
`capabilities`; empty `capabilities` means the token's roles do not match the
configured values.

## Service callers (ADK agents, MCP tools)

Use an Entra **application** identity (client credentials or managed identity)
with an app role mapped to `read` and/or `write`. They cannot approve. The
identity team grants the role assignment.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Startup error naming `ENTRA_*` | A required value is missing/invalid (GUID, https URL). |
| `401` for a token you believe is valid | Check `aud` matches `ENTRA_AUDIENCES` (v1 vs v2 tokens differ), `iss`/`tid` match your tenant, clock is correct. Server log shows the reason code. |
| `403` | Token is valid but its `roles`/`scp` match no configured value. Compare `/api/v1/me`. |
| `503` on every call | The server cannot fetch Microsoft's signing keys (network/proxy). Infrastructure task. |
