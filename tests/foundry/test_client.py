"""Mocked tests for the Foundry client. No network, no SDK, no paid calls."""

import logging
import unittest
from dataclasses import dataclass
from types import SimpleNamespace

from integrations.azure_foundry import (
    FoundryClient,
    FoundryOptions,
    FoundryOutputError,
    FoundryRequestError,
    FoundryTimeoutError,
)
from integrations.azure_foundry.client import base_url_for, parse_json_object

KEY = "sk-super-secret-key"


@dataclass(frozen=True)
class Settings:
    endpoint: str = "https://example.openai.azure.com/"
    api_key: str = KEY
    high_deployment: str = "dep-high"
    low_deployment: str = "dep-low"


def reply(text='{"ok": true}', status="completed", reason=None):
    return SimpleNamespace(
        id="resp_1",
        output_text=text,
        status=status,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        usage=SimpleNamespace(input_tokens=11, output_tokens=5),
    )


class FakeSDK:
    def __init__(self, response=None, error=None):
        self.calls = []
        self._response, self._error = response or reply(), error
        self.responses = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        return self._response


class APITimeoutError(Exception):
    pass


class APIStatusError(Exception):
    def __init__(self, status_code, body):
        super().__init__(body)
        self.status_code = status_code


class FoundryClientTests(unittest.TestCase):
    def client(self, sdk, **kw):
        return FoundryClient(Settings(), sdk_client=sdk, **kw)

    def test_base_url(self):
        self.assertEqual(
            base_url_for("https://x.openai.azure.com/"),
            "https://x.openai.azure.com/openai/v1/",
        )
        self.assertEqual(
            base_url_for("https://x.openai.azure.com/openai/v1"),
            "https://x.openai.azure.com/openai/v1/",
        )

    def test_low_tier_request(self):
        sdk = FakeSDK()
        result = self.client(sdk).respond("sys", "usr", tier="low")
        call = sdk.calls[0]
        self.assertEqual(call["model"], "dep-low")
        self.assertEqual(call["instructions"], "sys")
        self.assertEqual(call["input"], "usr")
        self.assertEqual(call["temperature"], 0.0)
        self.assertEqual(call["max_output_tokens"], 2000)
        self.assertEqual(call["text"], {"format": {"type": "json_object"}})
        self.assertFalse(call["store"])
        self.assertNotIn("reasoning", call)
        self.assertEqual((result.input_tokens, result.output_tokens), (11, 5))
        self.assertEqual(result.deployment, "dep-low")

    def test_high_tier_omits_temperature(self):
        sdk = FakeSDK()
        self.client(sdk).respond("s", "u", tier="high")
        call = sdk.calls[0]
        self.assertEqual(call["model"], "dep-high")
        self.assertNotIn("temperature", call)
        self.assertNotIn("text", call)
        self.assertEqual(call["max_output_tokens"], 8000)

    def test_reasoning_effort_and_override(self):
        sdk = FakeSDK()
        opts = FoundryOptions.from_env(
            {
                "AZURE_AI_FOUNDRY_HIGH_REASONING_EFFORT": "low",
                "AZURE_AI_FOUNDRY_HIGH_MAX_OUTPUT_TOKENS": "1234",
            }
        )
        self.client(sdk, options=opts).respond("s", "u", tier="high")
        self.assertEqual(sdk.calls[0]["reasoning"], {"effort": "low"})
        self.assertEqual(sdk.calls[0]["max_output_tokens"], 1234)
        self.client(sdk).respond("s", "u", tier="low", max_output_tokens=50)
        self.assertEqual(sdk.calls[1]["max_output_tokens"], 50)

    def test_bad_env_option(self):
        with self.assertRaises(Exception):
            FoundryOptions.from_env({"AZURE_AI_FOUNDRY_TIMEOUT_SECONDS": "abc"})

    def test_unknown_tier(self):
        with self.assertRaises(ValueError):
            self.client(FakeSDK()).respond("s", "u", tier="medium")

    def test_complete_json_variants(self):
        for text in ('{"a": 1}', '```json\n{"a": 1}\n```', 'Here: {"a": 1} done'):
            sdk = FakeSDK(reply(text))
            self.assertEqual(
                self.client(sdk).complete_json("s", "u", tier="low"), {"a": 1}
            )

    def test_invalid_json_and_non_object(self):
        for text in ("not json", "[1, 2]", "{broken"):
            with self.assertRaises(FoundryOutputError):
                parse_json_object(text)

    def test_empty_incomplete_failed(self):
        for response, fragment in (
            (reply(""), "no text"),
            (reply("{}", status="incomplete", reason="max_output_tokens"), "incomplete"),
            (reply("{}", status="failed"), "failed"),
        ):
            with self.assertRaises(FoundryOutputError) as ctx:
                self.client(FakeSDK(response)).respond("s", "u", tier="low")
            self.assertIn(fragment, str(ctx.exception))

    def test_timeout_and_status_errors(self):
        with self.assertRaises(FoundryTimeoutError):
            self.client(FakeSDK(error=APITimeoutError("slow"))).respond(
                "s", "u", tier="low"
            )
        with self.assertRaises(FoundryRequestError) as ctx:
            self.client(FakeSDK(error=APIStatusError(429, "body " + KEY + " INVOICE-1"))).respond(
                "s", "u", tier="low"
            )
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertNotIn("INVOICE-1", str(ctx.exception))

    def test_no_secret_or_content_in_repr_or_logs(self):
        client = self.client(FakeSDK())
        self.assertNotIn(KEY, repr(client))
        with self.assertLogs("integrations.azure_foundry", logging.INFO) as logs:
            client.respond("SYSTEM-PROMPT", "INVOICE-DATA-123", tier="low", purpose="prebill")
        joined = "\n".join(logs.output)
        self.assertNotIn(KEY, joined)
        self.assertNotIn("INVOICE-DATA-123", joined)
        self.assertNotIn("SYSTEM-PROMPT", joined)
        self.assertIn("dep-low", joined)

    def test_default_sdk_construction_is_lazy_and_reports_missing_sdk(self):
        import builtins

        real = builtins.__import__

        def no_openai(name, *a, **k):
            if name == "openai":
                raise ImportError(name)
            return real(name, *a, **k)

        builtins.__import__ = no_openai
        try:
            from integrations.azure_foundry import FoundrySDKUnavailableError

            with self.assertRaises(FoundrySDKUnavailableError):
                FoundryClient(Settings())
        finally:
            builtins.__import__ = real


if __name__ == "__main__":
    unittest.main()
