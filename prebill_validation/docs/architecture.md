# BillGuard architecture

```mermaid
flowchart LR
  UI[Owner review screen] --> API[FastAPI review API]
  API --> ORCH[ADK workflow coordinator]
  ORCH --> PRE[Pre-bill agent]
  ORCH --> COL[Collections agent]
  ORCH --> REP[Reply agent]
  PRE --> READ[Read-only mock business system]
  COL --> READ
  REP --> MAIL[Simulated mailbox]
  ORCH --> DB[(SQLite local demo)]
  API --> DB
  API --> AUDIT[Audit events and approval records]
  PRE --> CHECK[Independent arithmetic/output validation]
  CHECK --> API
  API -. owner approval only .-> RELEASE[Mock invoice release draft]
  API -. owner approval only .-> SEND[Example.test message sink]
```

The sample uses a deterministic mock agent for local/offline evaluation. With `AGENT_MODE=adk`,
the optional adapter invokes Google ADK agents using LiteLLM's Azure OpenAI provider. The
orchestrator owns the workflow; agent outputs are schema-validated and pre-bill arithmetic is
independently recomputed before use. The LLM can propose actions but has no tool for invoice
release or external email.

## Trust boundaries and controls

- **Evidence:** synthetic records only; acceptance certificates are generated PDFs. Contract
  terms, purchase orders, shipments, and acceptance records are read-only to the agent.
- **Drafts:** agent writes are limited to internal pre-bill results, collections drafts, reply
  state, and audit records.
- **Human controls:** release requires a passed pre-bill result. Message delivery requires a
  pending draft and owner approval. The local demo checks the configured owner email but does
  not authenticate its identity; production must enforce Entra ID authentication and role
  assignment before exposing approval endpoints.
- **External effects:** delivery is a simulated sink only. The API does not send actual email.
- **Held-out split:** `train/` is the only invoice/reply split seeded into the local mock system.
  `test/` input data has no labels; labels live separately and are read only by the evaluation
  command.
- **Failure handling:** malformed model responses, failed arithmetic checks, unknown evidence,
  low confidence, and unsupported states must be flagged for human review rather than silently
  defaulted.

## Azure target (pending resource-group confirmation)

Use an Azure Container Apps deployment for the API/reviewer, Azure Database for PostgreSQL for
persistent operational state, Azure Blob Storage for evidence, Key Vault for secrets, managed
identity for resource access, Entra ID for sign-in and owner roles, and Azure Monitor for logs
and usage. An Azure Container Apps Job can run a daily collections sweep. Choose an available
Azure OpenAI deployment through ADK/LiteLLM after the AI team confirms model, region, quota,
budget, and version.

Do not treat the local SQLite store, prompt email approval, or placeholder Bicep as production
ready. The exact Azure services must be approved and tagged within the provided resource group.

