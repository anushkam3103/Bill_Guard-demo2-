# ADR 0001: Initial BillGuard architecture

- **Status:** Proposed; share with Parkar AI Team before provisioning.
- **Date:** 2026-12-01
- **Decision owners:** BillGuard project team

## Context

The workflow must validate pre-bill evidence, conduct stateful daily collections, classify
replies, expose a review screen, preserve an audit trail, use synthetic-only records, and
require named-owner approval before releasing invoices or customer messages. Every model
calculation must show its working and be independently checked.

## Decision

Use bounded pre-bill, collections, and reply agents under one explicit orchestrator. Use Google
ADK for agent execution with LiteLLM's Azure OpenAI provider, behind an adapter so a model or
framework can be changed without rewriting the API/domain. Use FastAPI for the review/API layer.
Use SQLite only for local synthetic development; target PostgreSQL for a deployed service.
Keep business-system access read-only and model all write effects as internal drafts until
owner approval. Generate deterministic synthetic data and separate 20% held-out inputs/labels.

## Options considered

1. **Google ADK + LiteLLM + Azure OpenAI** — selected for an ADK orchestration workflow with an
   Azure-hosted model. The adapter keeps provider details out of business workflow code.
2. **Microsoft Semantic Kernel** — strong Azure/.NET alignment and a reasonable alternative;
   not selected because the team explicitly plans ADK.
3. **Direct provider SDK calls only** — simpler initially, but would require building more of the
   agent orchestration and lifecycle ourselves.

## Consequences

- ADK and LiteLLM are optional dependencies; offline mock mode supports deterministic tests.
- Azure OpenAI/ADK compatibility, model deployment availability, token limits, and output
  schemas must be validated against the actual resource-group deployment.
- The local owner-email field is a demo gate, not identity authentication. Entra ID and a
  server-verified owner role are mandatory before deployment.
- Bicep is only a deployment starting point until database, storage, ingress, auth, and budget
  decisions are confirmed.

## Cost expectation

No Azure price estimate is asserted before region, model, quota, expected invoice/reply volume,
retention, and hosting SKU are known. Compare cost per task from logged model token usage with
the resource group's pricing and budget after the AI team confirms the allowed services.

