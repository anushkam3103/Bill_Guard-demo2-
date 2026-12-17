"""Reusable Azure AI Foundry client built on the OpenAI Responses API.

The client is configured with an object shaped like
``backend.app.config.FoundrySettings`` (endpoint, api_key, high_deployment,
low_deployment). It does not import the backend package, so it can be used from
``agents/`` without name clashes or circular imports. It performs no routing: the
caller names the tier ("low" or "high"). It never decides anything about an
invoice; it only returns model text.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Mapping, Protocol

from .errors import (
    FoundryError,
    FoundryOutputError,
    FoundryRequestError,
    FoundrySDKUnavailableError,
    FoundryTimeoutError,
)

logger = logging.getLogger("integrations.azure_foundry")

Tier = Literal["low", "high"]
_V1_SUFFIX = "openai/v1/"


class SettingsLike(Protocol):
    endpoint: str
    api_key: str
    high_deployment: str
    low_deployment: str


@dataclass(frozen=True)
class ModelProfile:
    """Request parameters that differ between model families.

    Reasoning models (e.g. the high tier) reject ``temperature``; set it to None
    and optionally choose ``reasoning_effort``. Non-reasoning models (e.g. the low
    tier) use ``temperature``. ``json_mode`` asks the service to enforce a JSON
    object; turn it off if a deployment rejects it (JSON is still parsed leniently).
    """

    max_output_tokens: int
    temperature: float | None = None
    reasoning_effort: str | None = None
    json_mode: bool = True


@dataclass(frozen=True)
class FoundryOptions:
    timeout_seconds: float = 60.0
    max_retries: int = 2
    low: ModelProfile = field(
        default_factory=lambda: ModelProfile(2000, temperature=0.0, json_mode=True)
    )
    high: ModelProfile = field(
        default_factory=lambda: ModelProfile(8000, temperature=None, json_mode=False)
    )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "FoundryOptions":
        """Optional tuning only; connection settings come from FoundrySettings."""
        env = os.environ if env is None else env
        base = cls()

        def num(name: str, cast: Any, default: Any) -> Any:
            raw = (env.get(name) or "").strip()
            if not raw:
                return default
            try:
                value = cast(raw)
            except ValueError as exc:
                raise FoundryError(f"{name} must be a number") from exc
            if value < 0:
                raise FoundryError(f"{name} must not be negative")
            return value

        effort = (env.get("AZURE_AI_FOUNDRY_HIGH_REASONING_EFFORT") or "").strip() or None
        return cls(
            timeout_seconds=num(
                "AZURE_AI_FOUNDRY_TIMEOUT_SECONDS", float, base.timeout_seconds
            ),
            max_retries=num("AZURE_AI_FOUNDRY_MAX_RETRIES", int, base.max_retries),
            low=replace(
                base.low,
                max_output_tokens=num(
                    "AZURE_AI_FOUNDRY_LOW_MAX_OUTPUT_TOKENS",
                    int,
                    base.low.max_output_tokens,
                ),
            ),
            high=replace(
                base.high,
                max_output_tokens=num(
                    "AZURE_AI_FOUNDRY_HIGH_MAX_OUTPUT_TOKENS",
                    int,
                    base.high.max_output_tokens,
                ),
                reasoning_effort=effort,
            ),
        )


@dataclass(frozen=True)
class FoundryResult:
    text: str
    tier: Tier
    deployment: str
    input_tokens: int | None
    output_tokens: int | None
    latency_seconds: float
    response_id: str | None = None


def base_url_for(endpoint: str) -> str:
    """Azure OpenAI v1 base URL; tolerates an endpoint that already ends in /openai/v1."""
    base = endpoint.strip().rstrip("/") + "/"
    if base.endswith("/" + _V1_SUFFIX):
        return base
    return base + _V1_SUFFIX


def parse_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating markdown fences or surrounding prose."""
    candidate = text.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", candidate, re.DOTALL)
    if fenced:
        candidate = fenced.group(1)
    try:
        value = json.loads(candidate)
    except ValueError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start < 0 or end <= start:
            raise FoundryOutputError("model output is not valid JSON") from None
        try:
            value = json.loads(candidate[start : end + 1])
        except ValueError:
            raise FoundryOutputError("model output is not valid JSON") from None
    if not isinstance(value, dict):
        raise FoundryOutputError("model output is not a JSON object")
    return value


def _translate(exc: Exception) -> FoundryError:
    """Map an SDK exception to a Foundry error without echoing request/response bodies."""
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    status = status if isinstance(status, int) else None
    if "Timeout" in name:
        return FoundryTimeoutError("Foundry request timed out")
    if status is not None:
        return FoundryRequestError(
            f"Foundry request failed ({name}, HTTP {status})", status_code=status
        )
    return FoundryRequestError(f"Foundry request failed ({name})")


class FoundryClient:
    """One shared client for all agents. Thread-safe: no per-call state is stored."""

    def __init__(
        self,
        settings: SettingsLike,
        options: FoundryOptions | None = None,
        *,
        sdk_client: Any | None = None,
    ):
        self._deployments = {"low": settings.low_deployment, "high": settings.high_deployment}
        self._options = options or FoundryOptions()
        self._sdk = sdk_client
        self._endpoint = settings.endpoint
        self._api_key = settings.api_key
        if sdk_client is None:
            self._sdk = self._build_sdk_client()

    def __repr__(self) -> str:  # never include the key
        return f"FoundryClient(deployments={self._deployments!r})"

    def _build_sdk_client(self) -> Any:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise FoundrySDKUnavailableError(
                "The 'openai' package is not installed (need >= 1.66.0)"
            ) from exc
        sdk = OpenAI(
            base_url=base_url_for(self._endpoint),
            api_key=self._api_key,
            timeout=self._options.timeout_seconds,
            max_retries=self._options.max_retries,
        )
        if not hasattr(sdk, "responses"):
            raise FoundrySDKUnavailableError(
                "The installed 'openai' package has no Responses API (need >= 1.66.0)"
            )
        return sdk

    def deployment_for(self, tier: Tier) -> str:
        try:
            return self._deployments[tier]
        except KeyError:
            raise ValueError(f"unknown tier: {tier!r}") from None

    def _profile(self, tier: Tier) -> ModelProfile:
        self.deployment_for(tier)
        return self._options.low if tier == "low" else self._options.high

    def respond(
        self,
        system: str,
        user: str,
        *,
        tier: Tier,
        purpose: str = "unspecified",
        max_output_tokens: int | None = None,
    ) -> FoundryResult:
        """Call the tier's deployment once and return its text and usage."""
        deployment = self.deployment_for(tier)
        profile = self._profile(tier)
        params: dict[str, Any] = {
            "model": deployment,
            "instructions": system,
            "input": user,
            "max_output_tokens": max_output_tokens or profile.max_output_tokens,
            "store": False,
        }
        if profile.temperature is not None:
            params["temperature"] = profile.temperature
        if profile.reasoning_effort:
            params["reasoning"] = {"effort": profile.reasoning_effort}
        if profile.json_mode:
            params["text"] = {"format": {"type": "json_object"}}

        started = time.monotonic()
        try:
            response = self._sdk.responses.create(**params)
        except FoundryError:
            raise
        except Exception as exc:
            error = _translate(exc)
            logger.warning(
                "foundry call failed tier=%s deployment=%s purpose=%s error=%s",
                tier, deployment, purpose, error,
            )
            raise error from None
        latency = time.monotonic() - started

        text = getattr(response, "output_text", None) or ""
        status = getattr(response, "status", None)
        if status == "incomplete":
            details = getattr(response, "incomplete_details", None)
            reason = getattr(details, "reason", None) or "unknown"
            raise FoundryOutputError(f"model output was incomplete ({reason})")
        if status == "failed":
            raise FoundryOutputError("model response failed")
        if not text.strip():
            raise FoundryOutputError("model returned no text")

        usage = getattr(response, "usage", None)
        result = FoundryResult(
            text=text,
            tier=tier,
            deployment=deployment,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            latency_seconds=latency,
            response_id=getattr(response, "id", None),
        )
        logger.info(
            "foundry call tier=%s deployment=%s purpose=%s latency=%.2fs in=%s out=%s",
            tier, deployment, purpose, latency, result.input_tokens, result.output_tokens,
        )
        return result

    def complete_json(
        self,
        system: str,
        user: str,
        *,
        tier: Tier,
        purpose: str = "unspecified",
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Like respond(), then parse the text as one JSON object."""
        result = self.respond(
            system,
            user,
            tier=tier,
            purpose=purpose,
            max_output_tokens=max_output_tokens,
        )
        return parse_json_object(result.text)
