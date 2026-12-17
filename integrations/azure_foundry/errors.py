"""Exceptions raised by the Foundry client. Messages never contain secrets or prompts."""

from __future__ import annotations


class FoundryError(RuntimeError):
    """Base class for every Foundry client failure."""


class FoundrySDKUnavailableError(FoundryError):
    """The OpenAI SDK is missing or too old to provide the Responses API."""


class FoundryRequestError(FoundryError):
    """The service call failed (HTTP status, connection, rate limit, ...)."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class FoundryTimeoutError(FoundryRequestError):
    """The service call timed out."""


class FoundryOutputError(FoundryError):
    """The call succeeded but the output is empty, truncated or not valid JSON."""
