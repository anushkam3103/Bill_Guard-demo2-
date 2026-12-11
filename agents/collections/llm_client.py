"""The only place in the Collections module that talks to the language model.

Every other file calls `get_client().complete_json(...)`. If the model or the
provider changes (e.g. Azure AI Foundry settings), only this file changes.

Configuration comes from environment variables, never from code:
    LLM_ENDPOINT   full chat-completions URL (https only)
    LLM_API_KEY    secret key (never commit it, never log it)
    LLM_MODEL      model / deployment name (optional for some providers)
    LLM_AUTH_HEADER   header that carries the key (default: api-key)
    LLM_TIMEOUT_SECONDS, LLM_MAX_RETRIES   optional tuning
"""

import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

# Status codes worth retrying: rate limit and temporary server problems.
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    """Raised for any model problem. Messages are safe to show: no keys, no prompts."""


class LLMClient: #the actual phone 
    def __init__(self, endpoint, api_key, model="", auth_header="api-key",
                 timeout=30, max_retries=2, retry_wait=1.0):
        # Only allow encrypted connections (plain http is allowed for local tests only).
        local = endpoint.startswith(("http://127.0.0.1", "http://localhost"))
        if not (endpoint.startswith("https://") or local):
            raise LLMError("LLM_ENDPOINT must start with https://")
        self._endpoint = endpoint
        self._api_key = api_key  # kept private and never printed or logged
        self._model = model
        self._auth_header = auth_header
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_wait = retry_wait

    def complete_json(self, system_prompt, user_prompt): #sengs a question and gives back answer qas a python dicitonary
        """Send a prompt and return the model's answer parsed as a JSON dict."""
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

        data = self._post_with_retries(body)
        self._log_usage(data)
        return self._extract_json(data)

    def _post_with_retries(self, body):
        """POST the request, retrying only on temporary failures."""
        payload = json.dumps(body).encode("utf-8")
        attempts = self._max_retries + 1
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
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
                logger.info("llm_call ok attempt=%d seconds=%.2f",
                            attempt, time.monotonic() - started)
                return result
            except urllib.error.HTTPError as exc:
                # Log only the status code, never the response body or headers.
                logger.warning("llm_call http_status=%d attempt=%d", exc.code, attempt)
                if exc.code not in RETRYABLE_STATUS:
                    raise LLMError(f"Model request rejected (HTTP {exc.code})") from None
            except (urllib.error.URLError, socket.timeout, TimeoutError):
                logger.warning("llm_call network_error attempt=%d", attempt)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise LLMError("Model returned an unreadable response") from None

            if attempt < attempts:
                time.sleep(self._retry_wait * attempt)  # wait a bit longer each time
        raise LLMError("Model is unavailable after retries")

    @staticmethod
    def _extract_json(data):
        """Pull the answer text out of the response and parse it as JSON."""
        try:
            text = data["choices"][0]["message"]["content"]
            parsed = json.loads(text)
        except (KeyError, IndexError, TypeError):
            raise LLMError("Model response had an unexpected shape") from None
        except json.JSONDecodeError:
            raise LLMError("Model did not return valid JSON") from None
        if not isinstance(parsed, dict):
            raise LLMError("Model JSON was not an object")
        return parsed

    @staticmethod
    def _log_usage(data):
        """Record token counts, as the brief requires for every model call."""
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict):
            logger.info("llm_usage prompt_tokens=%s completion_tokens=%s",
                        usage.get("prompt_tokens"), usage.get("completion_tokens"))


class FakeLLMClient:
    """Stand-in for tests: returns prepared answers, no network, no cost."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []  # lets a test check what was sent

    def complete_json(self, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        if not self._responses:
            raise LLMError("FakeLLMClient has no more prepared responses")
        return self._responses.pop(0)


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
    )
