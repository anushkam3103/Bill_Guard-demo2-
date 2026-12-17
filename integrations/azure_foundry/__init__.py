"""Azure AI Foundry integration for BillGuard (client; routing is added separately)."""

from .client import (
    FoundryClient,
    FoundryOptions,
    FoundryResult,
    ModelProfile,
    Tier,
)
from .router import Attempt, ModelRouter, RoutedResult
from .routing import (
    ComplexitySignals,
    RoutingDecision,
    RoutingThresholds,
    decide_tier,
    signals_from_record,
)
from .usability import prebill_output_problem
from .errors import (
    FoundryError,
    FoundryOutputError,
    FoundryRequestError,
    FoundrySDKUnavailableError,
    FoundryTimeoutError,
)

__all__ = [
    "Attempt",
    "ComplexitySignals",
    "ModelRouter",
    "RoutedResult",
    "RoutingDecision",
    "RoutingThresholds",
    "decide_tier",
    "prebill_output_problem",
    "signals_from_record",
    "FoundryClient",
    "FoundryError",
    "FoundryOptions",
    "FoundryOutputError",
    "FoundryRequestError",
    "FoundryResult",
    "FoundrySDKUnavailableError",
    "FoundryTimeoutError",
    "ModelProfile",
    "Tier",
]
