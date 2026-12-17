"""Is a prebill model answer usable? Structural checks only; never a confidence score."""

from __future__ import annotations

from typing import Any


def prebill_output_problem(answer: dict[str, Any], invoice_id: str | None) -> str | None:
    """Return a short code if the answer cannot be used, else None.

    The checks are the schema the agent already requires (LLMAnswer, which includes
    the allowed decisions and variance codes) plus three consistency rules. They do
    not judge whether the model's conclusion is right; the agent's existing
    validation still does that.
    """
    # Imported here so the router has no import-time dependency on the agent.
    from pydantic import ValidationError

    from agents.prebill.llm_agent import LLMAnswer

    try:
        parsed = LLMAnswer.model_validate(answer)
    except (ValidationError, TypeError, ValueError):
        return "SCHEMA_INVALID"
    if invoice_id is not None and parsed.invoice_id != invoice_id:
        return "WRONG_INVOICE_ID"
    if parsed.decision == "passed" and parsed.variances:
        return "PASSED_WITH_VARIANCES"
    if parsed.decision != "needs_review" and not parsed.calculation_working.strip():
        return "NO_CALCULATION_WORKING"
    return None
