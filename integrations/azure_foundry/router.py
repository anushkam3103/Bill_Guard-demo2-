"""Model router: picks the tier with routing.decide_tier and calls the Foundry client.

Separate from the client (which only sends requests). Rules:
* Low tier first unless a routing rule sends the request straight to high.
* Exactly one low -> high fallback, only when the low answer is unusable: invalid
  or empty JSON, incomplete output, or a failed ``validator`` check.
* Never switch tiers because of authentication errors, API errors, rate limits or
  timeouts; those are raised to the caller.
* The model's own confidence is never read here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from .client import FoundryClient, Tier, parse_json_object
from .errors import FoundryOutputError
from .routing import (
    ComplexitySignals,
    RoutingDecision,
    RoutingThresholds,
    decide_tier,
)

logger = logging.getLogger("integrations.azure_foundry.router")

OUTPUT_UNUSABLE = "OUTPUT_UNUSABLE"

Validator = Callable[[dict[str, Any]], "str | None"]


@dataclass(frozen=True)
class Attempt:
    tier: Tier
    deployment: str
    outcome: str  # "ok" or a problem code
    input_tokens: int | None
    output_tokens: int | None
    latency_seconds: float


@dataclass(frozen=True)
class RoutedResult:
    data: dict[str, Any]
    decision: RoutingDecision
    tier_used: Tier
    escalated: bool
    escalation_reason: str | None
    attempts: tuple[Attempt, ...]
    unresolved_problem: str | None  # set if the final (high) answer still failed validator


class ModelRouter:
    def __init__(
        self,
        client: FoundryClient,
        thresholds: RoutingThresholds = RoutingThresholds(),
    ):
        self._client = client
        self._thresholds = thresholds

    def decide(
        self,
        signals: ComplexitySignals | None,
        *,
        requires_high_reasoning: bool = False,
    ) -> RoutingDecision:
        return decide_tier(
            signals,
            requires_high_reasoning=requires_high_reasoning,
            thresholds=self._thresholds,
        )

    def route_json(
        self,
        system: str,
        user: str,
        *,
        purpose: str,
        signals: ComplexitySignals | None,
        requires_high_reasoning: bool = False,
        validator: Validator | None = None,
    ) -> RoutedResult:
        decision = self.decide(signals, requires_high_reasoning=requires_high_reasoning)
        self._log_decision(purpose, decision, signals)
        attempts: list[Attempt] = []

        if decision.tier == "high":
            data, problem = self._attempt("high", system, user, purpose, validator, attempts)
            if data is None:  # unusable JSON from high: nothing further to fall back to
                raise FoundryOutputError("high-tier output is not usable JSON")
            return RoutedResult(data, decision, "high", False, None, tuple(attempts), problem)

        data, problem = self._attempt("low", system, user, purpose, validator, attempts)
        if data is not None and problem is None:
            return RoutedResult(data, decision, "low", False, None, tuple(attempts), None)

        logger.warning(
            "escalating low->high purpose=%s reason=%s", purpose, problem
        )
        data, final_problem = self._attempt("high", system, user, purpose, validator, attempts)
        if data is None:
            raise FoundryOutputError("high-tier output is not usable JSON")
        return RoutedResult(data, decision, "high", True, problem, tuple(attempts), final_problem)

    def _attempt(
        self,
        tier: Tier,
        system: str,
        user: str,
        purpose: str,
        validator: Validator | None,
        attempts: list[Attempt],
    ) -> tuple[dict[str, Any] | None, str | None]:
        """One call. Request/timeout/auth errors propagate. Returns (data, problem)."""
        try:
            result = self._client.respond(system, user, tier=tier, purpose=purpose)
        except FoundryOutputError:  # empty or incomplete output: unusable, not an API error
            attempts.append(
                Attempt(tier, self._client.deployment_for(tier), OUTPUT_UNUSABLE, None, None, 0.0)
            )
            return None, OUTPUT_UNUSABLE
        try:
            data = parse_json_object(result.text)
        except FoundryOutputError:
            self._record(attempts, result, OUTPUT_UNUSABLE)
            return None, OUTPUT_UNUSABLE
        problem = validator(data) if validator else None
        self._record(attempts, result, problem or "ok")
        return data, problem

    @staticmethod
    def _record(attempts: list[Attempt], result: Any, outcome: str) -> None:
        attempts.append(
            Attempt(
                result.tier,
                result.deployment,
                outcome,
                result.input_tokens,
                result.output_tokens,
                result.latency_seconds,
            )
        )

    @staticmethod
    def _log_decision(
        purpose: str, decision: RoutingDecision, signals: ComplexitySignals | None
    ) -> None:
        # Counts and rule codes only: no invoice data, prompts or credentials.
        logger.info(
            "route tier=%s reasons=%s purpose=%s signals=%s",
            decision.tier,
            ",".join(decision.reasons) or "-",
            purpose,
            signals,
        )
