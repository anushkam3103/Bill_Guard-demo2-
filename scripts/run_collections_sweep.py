"""Run one non-sending collections sweep; schedule this command daily as needed."""

import argparse
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from agents.collections.collections_runner import (
    CollectionsRunner,
    CollectionsRunnerError,
    DailySweepResult,
)
from agents.collections.draft_store import DraftStoreError
from agents.collections.llm_client import LLMError
from agents.collections.payment_tracker import PaymentTrackerError
from app.config import DATA_DIR


def _serialize_result(
    runner: CollectionsRunner,
    result: DailySweepResult,
) -> dict[str, Any]:
    customer_outcomes = {}
    for customer_id, outcome in result.customer_outcomes.items():
        customer_outcomes[customer_id] = {
            "assessment": (
                outcome.assessment.model_dump(mode="json")
                if outcome.assessment is not None
                else None
            ),
            "escalation": (
                outcome.escalation.model_dump(mode="json")
                if outcome.escalation is not None
                else None
            ),
        }
    group_outcomes = {}
    for region, outcome in result.group_outcomes.items():
        group_outcomes[region] = {
            "assessment": (
                outcome.assessment.model_dump(mode="json")
                if outcome.assessment is not None
                else None
            ),
            "escalation_reason": outcome.escalation_reason,
        }
    new_draft_ids = {
        outcome.draft_id
        for outcome in result.draft_outcomes
        if outcome.draft_id is not None
    }
    for outcome in result.reply_outcomes:
        if outcome.draft_id is not None:
            new_draft_ids.add(outcome.draft_id)
    try:
        pending_drafts = [
            {
                "draft_id": stored.draft_id,
                "draft": stored.draft.model_dump(mode="json"),
                "created_at": stored.created_at,
            }
            for stored in runner.draft_store.list_pending()
            if stored.draft_id in new_draft_ids
        ]
    except DraftStoreError as exc:
        raise CollectionsRunnerError(
            "Pending drafts could not be loaded for owner review."
        ) from exc

    return {
        "as_of_date": result.as_of_date.isoformat(),
        "ranked_customer_ids": list(result.ranked_customer_ids),
        "customer_outcomes": customer_outcomes,
        "group_outcomes": group_outcomes,
        "reply_outcomes": [
            {
                "reply_id": outcome.reply_id,
                "classification": (
                    outcome.classification.model_dump(mode="json")
                    if outcome.classification is not None
                    else None
                ),
                "action": outcome.action.value,
                "reason": outcome.reason,
                "draft_id": outcome.draft_id,
            }
            for outcome in result.reply_outcomes
        ],
        "promise_outcomes": [
            {
                **asdict(outcome),
                "promised_date": outcome.promised_date.isoformat(),
                "action": outcome.action.value,
            }
            for outcome in result.promise_outcomes
        ],
        "draft_outcomes": [
            {
                "customer_id": outcome.customer_id,
                "invoice_ids": list(outcome.invoice_ids),
                "purpose": outcome.purpose.value,
                "action": outcome.action.value if outcome.action else None,
                "draft_id": outcome.draft_id,
                "escalation_reason": outcome.escalation_reason,
            }
            for outcome in result.draft_outcomes
        ],
        "call_tasks": [asdict(task) for task in result.call_tasks],
        "pending_drafts_for_owner_review": pending_drafts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--as-of-date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        runner = CollectionsRunner(data_dir=args.data_dir)
        result = runner.run_daily_sweep(args.as_of_date)
        payload = _serialize_result(runner, result)
        rendered = json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n"
        if args.output is None:
            print(rendered, end="")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
            print(f"Sweep result written to {args.output}")
    except (
        CollectionsRunnerError,
        DraftStoreError,
        LLMError,
        OSError,
        PaymentTrackerError,
        ValueError,
    ) as exc:
        parser.exit(1, f"Collections sweep failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
