"""Tests for the LLM client: success, retries, and safe failures. No real network."""

import io
import json
import os
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from agents.collections.llm_client import FakeLLMClient, LLMClient, LLMError, get_client

URL = "https://example.test/chat/completions"


def fake_response(content):
    """Build a fake HTTP response object holding a chat-completions style body."""
    body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
    response = MagicMock()
    response.read.return_value = body
    response.__enter__.return_value = response
    return response


def http_error(code):
    return urllib.error.HTTPError(URL, code, "error", {}, io.BytesIO(b""))


class LLMClientTests(unittest.TestCase):
    def make_client(self):
        return LLMClient(URL, "secret-key", retry_wait=0)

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
        with self.assertRaises(LLMError):
            self.make_client().complete_json("s", "u")

    @patch("urllib.request.urlopen")
    def test_error_message_never_contains_key(self, urlopen):
        urlopen.side_effect = http_error(401)
        try:
            self.make_client().complete_json("s", "u")
        except LLMError as exc:
            self.assertNotIn("secret-key", str(exc))

    def test_rejects_plain_http_endpoint(self):
        with self.assertRaises(LLMError):
            LLMClient("http://evil.example/chat", "k")

    def test_get_client_fails_closed_when_unconfigured(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LLMError):
                get_client()

    def test_fake_client_returns_prepared_answers(self):
        fake = FakeLLMClient([{"a": 1}])
        self.assertEqual(fake.complete_json("s", "u"), {"a": 1})
        with self.assertRaises(LLMError):
            fake.complete_json("s", "u")


if __name__ == "__main__":
    unittest.main()
