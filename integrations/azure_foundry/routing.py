"""Deterministic complexity routing: pure functions, no I/O, no model calls.

A request is routed to the high tier only when one of the fixed rules below fires.
The same signals always produce the same decision. Nothing the model says (including
any self-reported confidence) is an input.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .client import Tier

MANY_LINES = "MANY_LINES"
MANY_RELATED_INVOICES = "MANY_RELATED_INVOICES"
MULTIPLE_EVIDENCE_GAPS = "MULTIPLE_EVIDENCE_GAPS"
UNMATCHED_LINES = "UNMATCHED_LINES"
EXPLICIT_HIGH_COMPLEXITY = "EXPLICIT_HIGH_COMPLEXITY"


@dataclass(frozen=True)
class ComplexitySignals:
    """Counts taken from the evidence by plain code."""

    lines: int
    related_invoices: int
    evidence_gaps: int
    unmatched_lines: int


@dataclass(frozen=True)
class RoutingThresholds:
    """High tier when a count is strictly greater than its limit."""

    max_lines: int = 3
    max_related_invoices: int = 1
    max_evidence_gaps: int = 1
    max_unmatched_lines: int = 0


@dataclass(frozen=True)
class RoutingDecision:
    tier: Tier
    reasons: tuple[str, ...]


def signals_from_record(record: Mapping[str, Any]) -> ComplexitySignals:
    """Count signals on a prebill record as the agent receives it.

    Record shape (agents.prebill.llm_agent.model_input / context.add_related_invoices):
    ``lines`` (each with ``po_line_id``), ``po`` (with ``lines``), ``shipment``,
    ``acceptance``, ``acceptance_received``, ``related_invoices``.

    Evidence gaps, each counted once: purchase-order lines missing; shipment missing;
    acceptance missing or not received. Missing or malformed fields count as gaps or
    unmatched lines; this function never raises.
    """
    lines = record.get("lines") or []
    lines = lines if isinstance(lines, list) else []
    related = record.get("related_invoices") or []
    po = record.get("po")
    po_lines = po.get("lines") if isinstance(po, Mapping) else None
    po_line_ids = {
        line.get("po_line_id")
        for line in (po_lines if isinstance(po_lines, list) else [])
        if isinstance(line, Mapping) and line.get("po_line_id")
    }
    unmatched = sum(
        1
        for line in lines
        if not isinstance(line, Mapping) or line.get("po_line_id") not in po_line_ids
    )
    gaps = (
        (not po_lines)
        + (not record.get("shipment"))
        + (not record.get("acceptance") or record.get("acceptance_received") is False)
    )
    return ComplexitySignals(
        lines=len(lines),
        related_invoices=len(related) if isinstance(related, list) else 0,
        evidence_gaps=int(gaps),
        unmatched_lines=unmatched,
    )


def decide_tier(
    signals: ComplexitySignals | None,
    *,
    requires_high_reasoning: bool = False,
    thresholds: RoutingThresholds = RoutingThresholds(),
) -> RoutingDecision:
    """Return the tier and every rule that fired. No signals means no rule fires."""
    reasons: list[str] = []
    if requires_high_reasoning:
        reasons.append(EXPLICIT_HIGH_COMPLEXITY)
    if signals is not None:
        if signals.lines > thresholds.max_lines:
            reasons.append(MANY_LINES)
        if signals.related_invoices > thresholds.max_related_invoices:
            reasons.append(MANY_RELATED_INVOICES)
        if signals.evidence_gaps > thresholds.max_evidence_gaps:
            reasons.append(MULTIPLE_EVIDENCE_GAPS)
        if signals.unmatched_lines > thresholds.max_unmatched_lines:
            reasons.append(UNMATCHED_LINES)
    return RoutingDecision("high" if reasons else "low", tuple(reasons))
