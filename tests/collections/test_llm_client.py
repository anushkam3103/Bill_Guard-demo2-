"""Tests for the LLM client: success, retries, cost and safe failures. No real network.

Errors are checked with assertRaises, so a test fails loudly if the error we
expect never happens.
"""

import http.client
import io
import json
import os
import unittest
import urllib.error
from decimal import Decimal
from unittest.mock import MagicMock, patch

from agents.collections.llm_client import (
    FakeLLMClient,
    LLMClient,
    LLMError,
    LLMOutputError,
    get_client,
)

URL = "https://example.test/chat/completions"


def fake_response(content, usage=None):
    """Build a fake HTTP response holding a chat-completions style body."""
    data = {"choices": [{"message": {"content": content}}]}
    if usage:
        data["usage"] = usage
    response = MagicMock()
    response.read.return_value = json.dumps(data).encode()
    response.__enter__.return_value = response
    return response


def http_error(code):
    """Pretend the server answered with an error status."""
    return urllib.error.HTTPError(URL, code, "error", {}, io.BytesIO(b""))


class LLMClientTests(unittest.TestCase):
    def make_client(self, **options):
        # retry_wait=0 so the retry tests don't actually sleep.
        return LLMClient(URL, "secret-key", retry_wait=0, **options)

    @patch("urllib.request.urlopen")
    def test_returns_parsed_json(self, urlopen):
        urlopen.return_value = fake_response('{"answer": 42}')
        self.assertEqual(self.make_client().complete_json("s", "u"), {"answer": 42})

    @patch("urllib.request.urlopen")
    def test_retries_temporary_error_then_succeeds(self, urlopen):
        urlopen.side_effect = [http_error(503), fake_response('{"ok": true}')]
        self.assertEqual(self.make_client().complete_json("s", "u"), {"ok": True})
        self.assertEqual(urlopen.call_count, 2)

    @patch("urllib.request.urlopen")
    def test_retries_dropped_connection(self, urlopen):
        urlopen.side_effect = [http.client.IncompleteRead(b""), fake_response('{"ok": true}')]
        self.assertEqual(self.make_client().complete_json("s", "u"), {"ok": True})

    @patch("urllib.request.urlopen")
    def test_does_not_retry_auth_error(self, urlopen):
        urlopen.side_effect = http_error(401)
        with self.assertRaises(LLMError):
            self.make_client().complete_json("s", "u")
        self.assertEqual(urlopen.call_count, 1)

    @patch("urllib.request.urlopen")
    def test_gives_up_after_retries(self, urlopen):
        urlopen.side_effect = http_error(503)
        with self.assertRaises(LLMError):
            self.make_client().complete_json("s", "u")
        self.assertEqual(urlopen.call_count, 3)  # first try + 2 retries

    @patch("urllib.request.urlopen")
    def test_rejects_non_json_answer(self, urlopen):
        urlopen.return_value = fake_response("not json")
        with self.assertRaises(LLMOutputError):
            self.make_client().complete_json("s", "u")

    @patch("urllib.request.urlopen")
    def test_error_message_never_contains_key(self, urlopen):
        # A broken header is the sneaky case: Python's own error would show the key.
        urlopen.side_effect = ValueError("Invalid header value secret-key")
        with self.assertRaises(LLMError) as caught:
            self.make_client().complete_json("s", "u")
        self.assertNotIn("secret-key", str(caught.exception))

    @patch("urllib.request.urlopen")
    def test_logs_tokens_and_cost(self, urlopen):
        usage = {"prompt_tokens": 1000, "completion_tokens": 500}
        urlopen.return_value = fake_response('{"ok": true}', usage)
        client = self.make_client(input_price=Decimal("2"), output_price=Decimal("4"))
        with self.assertLogs("agents.collections.llm_client", level="INFO") as logs:
            client.complete_json("s", "u", purpose="ageing")
        self.assertEqual(client.last_usage["cost"], Decimal("4"))  # 2 + half of 4
        self.assertIn("purpose=ageing", "\n".join(logs.output))

    @patch("urllib.request.urlopen")
    def test_cost_is_unknown_without_prices(self, urlopen):
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        urlopen.return_value = fake_response('{"ok": true}', usage)
        client = self.make_client()
        client.complete_json("s", "u")
        self.assertIsNone(client.last_usage["cost"])

    def test_rejects_http_and_localhost(self):
        for url in ("http://evil.example/chat", "http://localhost:8000/chat",
                    "http://localhost.evil.example/chat"):
            with self.subTest(url=url), self.assertRaises(LLMError):
                LLMClient(url, "k")

    def test_get_client_fails_closed_when_unconfigured(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LLMError):
                get_client()

    def test_get_client_rejects_bad_price(self):
        settings = {"LLM_ENDPOINT": URL, "LLM_API_KEY": "k",
                    "LLM_PRICE_INPUT_PER_1K": "cheap"}
        with patch.dict(os.environ, settings, clear=True):
            with self.assertRaises(LLMError):
                get_client()

    def test_fake_client_returns_prepared_answers(self):
        fake = FakeLLMClient([{"a": 1}])
        self.assertEqual(fake.complete_json("s", "u"), {"a": 1})
        with self.assertRaises(LLMError):
            fake.complete_json("s", "u")


if __name__ == "__main__":
    unittest.main()
