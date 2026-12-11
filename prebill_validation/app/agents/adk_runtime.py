"""ADK-backed model adapter. Imported only when AGENT_MODE=adk is selected."""

import asyncio
import json
from typing import Any

from app.domain.models import CustomerReply
from app.domain.validators import evaluate_prebill_record


# use this adapter to call the hosted model only when ADK mode is configured.
class AdkAgent:
    # set up this adapter or service and check its required configuration.
    def __init__(self, settings: Any):
        # check this condition before deciding what to do next.
        if not settings.azure_openai_endpoint or not settings.azure_openai_api_key:
            raise RuntimeError(
                "Azure OpenAI endpoint and key must be configured via secret settings."
            )
        # check this condition before deciding what to do next.
        if not settings.azure_openai_deployment:
            raise RuntimeError("AZURE_OPENAI_DEPLOYMENT must be configured before ADK mode starts.")
        # I try this operation and handle a failure if it happens.
        try:
            from google.adk.agents import Agent
            from google.adk.models.lite_llm import LiteLlm
            from google.adk.runners import Runner
            from google.adk.sessions import InMemorySessionService
            from google.genai import types
        except ImportError as exc:
            raise RuntimeError(
                'Install the optional ADK dependencies with `pip install -e ".[adk]"`.'
            ) from exc

        self.settings = settings
        self.Agent = Agent
        self.Runner = Runner
        self.InMemorySessionService = InMemorySessionService
        self.types = types
        self.model = LiteLlm(
            model=f"azure/{settings.azure_openai_deployment}",
            api_base=settings.azure_openai_endpoint,
            api_key=settings.azure_openai_api_key,
            api_version=settings.azure_openai_api_version,
        )

    # send one bounded task to the model and make sure the answer comes back as a JSON object.
    def _run(self, task_name: str, instruction: str, payload: dict[str, Any]) -> dict[str, Any]:
        agent = self.Agent(name=task_name, model=self.model, instruction=instruction)
        session_service = self.InMemorySessionService()
        runner = self.Runner(agent=agent, app_name="billguard", session_service=session_service)

        # use execute here to keep this part of the logic easy to find and reuse.
        async def execute() -> dict[str, Any]:
            session = await session_service.create_session(
                app_name="billguard", user_id="billguard-agent"
            )
            message = self.types.Content(
                role="user", parts=[self.types.Part(text=json.dumps(payload, default=str))]
            )
            texts = []
            async for event in runner.run_async(
                user_id="billguard-agent", session_id=session.id, new_message=message
            ):
                # check this condition before deciding what to do next.
                if event.content and event.content.parts:
                    texts.extend(part.text for part in event.content.parts if part.text)
            response = "\n".join(texts).strip()
            # check this condition before deciding what to do next.
            if not response:
                raise RuntimeError(f"ADK task {task_name} returned no output.")
            # try this operation and handle a failure if it happens.
            try:
                value = json.loads(response)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"ADK task {task_name} did not return valid JSON.") from exc
            # check this condition before deciding what to do next.
            if not isinstance(value, dict):
                raise RuntimeError(f"ADK task {task_name} returned an invalid object.")
            return value

        return asyncio.run(execute())

    # compare the invoice with its PO, freight, shipment, acceptance, and contract evidence.
    def prebill(self, record: dict):
        return evaluate_prebill_record(record)

    # build the next collection action, but leave every draft waiting for approval.
    def collection_drafts(self, records: list[dict]):
        from app.domain.models import CollectionDraft

        output = self._run(
            "collections_agent",
            "For each released open invoice, calculate overdue days, ageing bucket, customer DSO, "
            "risk rank and next collections action using payment history and customer state. Do "
            "the arithmetic yourself and show working in the message rationale. Never send "
            "messages; create drafts for owner approval only. Return JSON {drafts:[...]} with "
            "draft_id, customer_id, invoice_id, action, risk_score, days_overdue, ageing_bucket, "
            "dso_days, message, risk_rationale, calculation_working, status. "
            "Do not repeat an action already recorded in state.",
            {"records": records},
        )
        rows = output.get("drafts")
        # check this condition before deciding what to do next.
        if not isinstance(rows, list):
            raise RuntimeError("ADK collections response must contain a drafts array.")
        return [CollectionDraft.model_validate(row) for row in rows]

    # look for plain-language clues in the reply and choose the next review action.
    def classify_reply(self, reply: CustomerReply):
        from app.domain.models import ReplyResult

        output = self._run(
            "customer_reply_agent",
            "Classify the customer reply as dispute, promise_to_pay, already_paid, query, or "
            "unknown. Extract a promised date only if explicit. Return JSON with reply_id, "
            "classification, promise_date (ISO date or null), explanation, "
            "next_action, confidence. "
            "A dispute must route to pre-bill recheck. "
            "Do not send customer messages.",
            reply.model_dump(mode="json"),
        )
        return ReplyResult.model_validate(output)
