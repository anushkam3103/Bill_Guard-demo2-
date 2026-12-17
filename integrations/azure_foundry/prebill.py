"""Prebill adapter: lets the existing LLMPrebillAgent use the model router.

The agent calls ``client.complete_json(system, user, purpose=...)`` once per
independent evaluation. This adapter keeps that signature, works out the routing
signals from the same JSON the agent sends, and routes each call on its own. It
never inspects or changes the agent's decision; it only returns the model's JSON.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any, Callable

from .client import FoundryClient, FoundryOptions
from .router import ModelRouter, RoutedResult
from .routing import ComplexitySignals, signals_from_record
from .usability import prebill_output_problem

logger = logging.getLogger("integrations.azure_foundry.prebill")

_FOUNDRY_VARIABLES = (
    "AZURE_AI_FOUNDRY_ENDPOINT",
    "AZURE_AI_FOUNDRY_KEY",
    "AZURE_AI_FOUNDRY_HIGH_DEPLOYMENT",
    "AZURE_AI_FOUNDRY_LOW_DEPLOYMENT",
)


class RoutedPrebillClient:
    def __init__(
        self,
        router: ModelRouter,
        on_route: Callable[[RoutedResult], None] | None = None,
    ):
        self._router = router
        self._on_route = on_route

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "unspecified",
        *,
        requires_high_reasoning: bool = False,
    ) -> dict[str, Any]:
        signals: ComplexitySignals | None = None
        invoice_id: str | None = None
        validator = None
        try:
            record = json.loads(user_prompt)
            if not isinstance(record, dict):
                raise ValueError("not an object")
        except ValueError:
            logger.warning("routing signals unavailable purpose=%s: input is not JSON", purpose)
        else:
            signals = signals_from_record(record)
            invoice_id = record.get("invoice_id")
        if purpose == "prebill":
            validator = lambda data: prebill_output_problem(data, invoice_id)  # noqa: E731
        elif signals is not None:
            logger.warning("routing signals ignored purpose=%s: not a prebill call", purpose)
            signals = None

        routed = self._router.route_json(
            system_prompt,
            user_prompt,
            purpose=purpose,
            signals=signals,
            requires_high_reasoning=requires_high_reasoning,
            validator=validator,
        )
        logger.info(
            "routed purpose=%s tier=%s escalated=%s reasons=%s attempts=%s",
            purpose,
            routed.tier_used,
            routed.escalated,
            ",".join(routed.decision.reasons) or "-",
            ",".join(f"{a.tier}:{a.outcome}" for a in routed.attempts),
        )
        if self._on_route is not None:
            self._on_route(routed)
        return routed.data


_cache_lock = threading.Lock()
_cached_client: Any = None


def _load_settings() -> Any | None:
    """Foundry settings from the backend's existing loader, or None if not applicable.

    Raises the loader's FoundryConfigurationError if Foundry is partly configured.
    """
    try:
        from app.config import FoundryConfigurationError, get_foundry_settings
    except ImportError:  # root-level app package, or backend not on the path
        return None
    try:
        return get_foundry_settings()
    except FoundryConfigurationError:
        if any((os.environ.get(name) or "").strip() for name in _FOUNDRY_VARIABLES):
            raise  # partly configured: fail clearly, do not fall back silently
        return None


def get_prebill_client() -> Any:
    """Process-wide prebill client, built once.

    Foundry router when configured; otherwise the existing single-model client
    (agents.collections.llm_client.get_client), exactly as before.
    """
    global _cached_client
    with _cache_lock:
        if _cached_client is None:
            settings = _load_settings()
            if settings is None:
                from agents.collections.llm_client import get_client

                logger.info("Foundry not configured: using the existing LLM client")
                _cached_client = get_client()
            else:
                client = FoundryClient(settings, FoundryOptions.from_env())
                _cached_client = RoutedPrebillClient(ModelRouter(client))
                logger.info("Foundry two-tier router configured")
        return _cached_client


def reset_prebill_client_cache() -> None:
    """For tests."""
    global _cached_client
    with _cache_lock:
        _cached_client = None
