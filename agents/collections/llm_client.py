"""The only place in the Collections module that talks to the language model.

Every other file calls `get_client().complete_json(...)`. If the model or the
provider changes (e.g. Azure AI Foundry settings), only this file changes.

Configuration comes from environment variables, never from code:
    LLM_ENDPOINT          full chat-completions URL (https only)
    LLM_API_KEY           secret key (never commit it, never log it)
    LLM_MODEL             model / deployment name (optional for some providers)
    LLM_AUTH_HEADER       header that carries the key (default: api-key)
    LLM_TIMEOUT_SECONDS, LLM_MAX_RETRIES              optional tuning
    LLM_PRICE_INPUT_PER_1K, LLM_PRICE_OUTPUT_PER_1K   used to log cost
"""

import http.client
import json
import logging
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

logger = logging.getLogger(__name__)

# Status codes worth retrying: rate limit and temporary server problems.
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    """Raised for any model problem. Messages are safe to show: no keys, no prompts."""


class LLMOutputError(LLMError):
    """The provider responded, but its model output was not valid JSON."""


class LLMClient:  # the actual phone line to the model
    def __init__(self, endpoint, api_key, model="", auth_header="api-key",
                 timeout=30, max_retries=2, retry_wait=1.0,
                 input_price=None, output_price=None):
        # Encrypted connections only. The brief says no localhost, so no exceptions.
        if not endpoint.startswith("https://"):
            raise LLMError("LLM_ENDPOINT must start with https://")
        self._endpoint = endpoint
        self._api_key = api_key  # kept private and never printed or logged
        self._model = model
        self._auth_header = auth_header
        self._timeout = timeout
        self._max_retries = max(0, max_retries)  # a negative number would mean no try at all
        self._retry_wait = retry_wait
        self._input_price = input_price    # price per 1,000 prompt tokens
        self._output_price = output_price  # price per 1,000 answer tokens
        self.last_usage = {}  # the evaluation harness reads this to total up cost
        self.usage_records = []

    def complete_json(self, system_prompt, user_prompt, purpose="unspecified"):
        """Send a prompt and return the model's answer as a Python dictionary.

        `purpose` is a short label like "ageing" or "reply", so the logs show
        what each call was for. Never put customer data in it.
        """
        self.last_usage = {}  # don't let an old call's numbers linger
        body = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0,  # we want repeatable answers, not creative ones
            "response_format": {"type": "json_object"},
        }
        if self._model:
            body["model"] = self._model

        data = self._post_with_retries(body, purpose)
        # Log usage before reading the answer: a bad answer still costs money.
        self._log_usage(data, purpose)
        return self._extract_json(data)

    def _post_with_retries(self, body, purpose):
        """POST the request, retrying only on temporary failures."""
        try:
            payload = json.dumps(body).encode("utf-8")
        except (TypeError, ValueError):
            raise LLMError("Prompt could not be converted to JSON") from None

        attempts = self._max_retries + 1
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            logger.info("llm_request purpose=%s model=%s attempt=%d",
                        purpose, self._model or "default", attempt)
            try:
                request = urllib.request.Request(
                    self._endpoint,
                    data=payload,
                    headers={
                        "Content-Type": "application/json",
                        self._auth_header: self._api_key,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=self._timeout) as response:
                    result = json.loads(response.read().decode("utf-8"))
                logger.info("llm_call ok purpose=%s attempt=%d seconds=%.2f",
                            purpose, attempt, time.monotonic() - started)
                return result
            except urllib.error.HTTPError as exc:
                # Log only the status code, never the response body or headers.
                logger.warning("llm_call purpose=%s http_status=%d attempt=%d",
                               purpose, exc.code, attempt)
                if exc.code not in RETRYABLE_STATUS:
                    raise LLMError(f"Model request rejected (HTTP {exc.code})") from None
            except (OSError, http.client.HTTPException):
                # Covers timeouts, dropped connections and half-finished replies.
                logger.warning("llm_call purpose=%s network_error attempt=%d",
                               purpose, attempt)
            except (json.JSONDecodeError, UnicodeDecodeError):
                logger.warning("llm_call purpose=%s unreadable_response", purpose)
                raise LLMError("Model returned an unreadable response") from None
            except ValueError:
                # A malformed header can echo the key in its error text, so hide it.
                raise LLMError("Model request could not be built, check the settings") from None

            if attempt < attempts:
                time.sleep(self._retry_wait * attempt)  # wait a bit longer each time
        raise LLMError("Model is unavailable after retries")

    @staticmethod
    def _extract_json(data):
        """Pull the answer text out of the response and parse it as JSON."""
        try:
            text = data["choices"][0]["message"]["content"]
            parsed = json.loads(text)
        except json.JSONDecodeError:
            raise LLMOutputError("Model did not return valid JSON") from None
        except (KeyError, IndexError, TypeError):
            raise LLMOutputError("Model response had an unexpected shape") from None
        if not isinstance(parsed, dict):
            raise LLMOutputError("Model JSON was not an object")
        return parsed

    def _log_usage(self, data, purpose):
        """Record tokens and cost, as the brief requires for every model call."""
        try:
            usage = data["usage"]
            prompt_tokens = int(usage["prompt_tokens"])
            answer_tokens = int(usage["completion_tokens"])
        except (KeyError, TypeError, ValueError):
            self.usage_records.append(
                {
                    "purpose": purpose,
                    "prompt_tokens": None,
                    "completion_tokens": None,
                    "cost": None,
                }
            )
            logger.warning("llm_usage purpose=%s tokens=unknown cost=unknown", purpose)
            return

        cost = None
        # Without prices we say "unknown" rather than pretend the call was free.
        if self._input_price is not None and self._output_price is not None:
            cost = (self._input_price * prompt_tokens
                    + self._output_price * answer_tokens) / 1000

        self.last_usage = {"prompt_tokens": prompt_tokens,
                           "completion_tokens": answer_tokens, "cost": cost}
        self.usage_records.append(
            {
                "purpose": purpose,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": answer_tokens,
                "cost": cost,
            }
        )
        logger.info("llm_usage purpose=%s prompt_tokens=%d completion_tokens=%d cost=%s",
                    purpose, prompt_tokens, answer_tokens,
                    "unknown" if cost is None else f"{cost:.6f}")


class FakeLLMClient:
    """Stand-in for tests: returns prepared answers, no network, no cost."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []  # lets a test check what was sent
        self.last_usage = {}

    def complete_json(self, system_prompt, user_prompt, purpose="unspecified"):
        self.calls.append((system_prompt, user_prompt))
        if not self._responses:
            raise LLMError("FakeLLMClient has no more prepared responses")
        return self._responses.pop(0)


def _price_from_env(name):
    """Read an optional price. Empty means unknown, junk is a setup mistake."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        price = Decimal(raw)
    except InvalidOperation:
        raise LLMError(f"{name} must be a number") from None
    if not price.is_finite() or price < 0:
        raise LLMError(f"{name} must be zero or more")
    return price


def get_client():
    """Build the real client from environment variables. Fails closed if unset."""
    endpoint = os.environ.get("LLM_ENDPOINT", "").strip()
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    if not endpoint or not api_key:
        raise LLMError("Model is not configured: set LLM_ENDPOINT and LLM_API_KEY")
    try:
        timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "30"))
        retries = int(os.environ.get("LLM_MAX_RETRIES", "2"))
    except ValueError:
        raise LLMError("LLM_TIMEOUT_SECONDS / LLM_MAX_RETRIES must be numbers") from None
    return LLMClient(
        endpoint=endpoint,
        api_key=api_key,
        model=os.environ.get("LLM_MODEL", "").strip(),
        auth_header=os.environ.get("LLM_AUTH_HEADER", "api-key").strip(),
        timeout=timeout,
        max_retries=retries,
        input_price=_price_from_env("LLM_PRICE_INPUT_PER_1K"),
        output_price=_price_from_env("LLM_PRICE_OUTPUT_PER_1K"),
    )
