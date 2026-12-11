# Deployment and setup

## Local synthetic development

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m ensurepip --upgrade
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
python -m data.generation.generate --output data/generated
python -m uvicorn app.main:app --reload
```

The API seeds only `data/generated/train/` on startup. The held-out invoice and reply input
files and their separate labels under `test/` are reserved for `python -m app.evaluation.run`.
Never copy test labels into prompts, development seeds, or agent inputs.

## ADK / Azure OpenAI

1. Obtain confirmation from Ananya / AI Team for the Parkar test resource group, allowed
   services/regions, Azure OpenAI deployment and API version, budget, identity, network
   ingress, and storage/database requirements.
2. Review [ADR 0001](adr/0001-initial-architecture.md) with the AI team before provisioning.
3. Install `pip install -e ".[adk]"`. Configure `AGENT_MODE=adk`, endpoint, deployment, and
   API version. Supply keys through Key Vault/managed identity or the approved secret mechanism;
   never add secrets to `.env` committed to source, source code, container image, or logs.
4. Configure Entra ID sign-in and an owner role at the ingress/API layer. The example local
   email check is not sufficient authentication for deployment.
5. Replace SQLite with the approved persistent database, store evidence in approved private
   storage, and retain append-only audit events. Enforce least privilege with a managed identity.
6. Configure a scheduled Container Apps Job for the daily sweep, request/event triggers for new
   invoices and replies, and alerting/cost tags within the resource group.
7. Build/push the image to the approved registry and deploy into the provided resource group.
   The included `infra/main.bicep` is a starter, not a production-ready deployment.
8. Run tests and the held-out evaluation. Confirm all human approvals, test-inbox allow-list,
   arithmetic checks, failure paths, and audit events before the demo.

## Deployment blockers / required Azure inputs

- Subscription and resource group ID/access.
- Allowed service list, Azure region, tags, budget, and spend alert thresholds.
- Azure OpenAI endpoint, deployment name/version, quota, and approved secret/identity method.
- Entra app/tenant, sign-in requirements, owner identity/role, and permitted ingress.
- Approved persistence and evidence-storage services, retention, and backup policy.
- Approved test inbox routing and daily job schedule.

No Azure resource has been created by this starter project.

