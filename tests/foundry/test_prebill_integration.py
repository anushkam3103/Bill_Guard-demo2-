"""Mocked tests: LLMPrebillAgent + RoutedPrebillClient + ModelRouter. No network."""

import logging
import sys
import types
import unittest
from unittest import mock

from agents.prebill.llm_agent import LLMPrebillAgent
from integrations.azure_foundry import (
    FoundryOutputError,
    FoundryRequestError,
    FoundryTimeoutError,
    ModelRouter,
)
from integrations.azure_foundry import prebill as prebill_module
from integrations.azure_foundry.client import FoundryResult
from integrations.azure_foundry.prebill import RoutedPrebillClient

import json

SECRET = "CONFIDENTIAL-CUSTOMER-9999"


def invoice(n_lines=1, **over):
    lines, po_lines = [], []
    for i in range(n_lines):
        pid = f"POL-{i}"
        lines.append({"description": f"Widget {i}", "quantity": "1", "unit": "each",
                      "unit_price": "10.00", "amount": "10.00", "po_line_id": pid,
                      "tax_rate": "0.00", "tax_amount": "0.00"})
        po_lines.append({"po_line_id": pid, "description": f"Widget {i}", "quantity": "1",
                         "unit_price": "10.00", "tax_rate": "0.00",
                         "total_invoiced_quantity": "1"})
    total = f"{10 * n_lines}.00"
    rec = {
        "invoice_id": "INV-TEST", "customer_id": SECRET, "invoice_number": "1001",
        "invoice_date": "2026-01-01", "due_date": "2026-01-31", "currency": "USD",
        "payment_terms": "Net 30", "po_number": "PO-1", "lines": lines,
        "freight": "0.00", "stated_total": total, "acceptance_received": True,
        "acceptance": {"signed": True}, "shipment": {"shipment_id": "SHIP-1"},
        "labels": [], "related_invoices": [],
        "po": {"terms": "Net 30", "freight_included": False, "lines": po_lines},
    }
    rec.update(over)
    return rec


def answer(n_lines=1, **changes):
    total = f"{10 * n_lines}.00"
    base = {
        "invoice_id": "INV-TEST", "decision": "passed", "severity": "none",
        "explanation": "Invoice matches the available evidence.", "variances": [],
        "draft_fix": "No correction required.", "calculated_total": total,
        "calculation_working": f"{n_lines} x 10.00 = {total}", "confidence": 0.9,
        "independently_verified": False,
    }
    return {**base, **changes}


class FakeFoundry:
    """Stands in for FoundryClient: scripted per call, records the tier of each call."""

    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def deployment_for(self, tier):
        return f"dep-{tier}"

    def respond(self, system, user, *, tier, purpose="x", max_output_tokens=None):
        self.calls.append(tier)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        return FoundryResult(text, tier, f"dep-{tier}", 10, 5, 0.1)


def agent_for(fake):
    routed = []
    client = RoutedPrebillClient(ModelRouter(fake), on_route=routed.append)
    return LLMPrebillAgent(client=client), routed


class AgentRoutingTests(unittest.TestCase):
    def test_low_tier_run(self):
        fake = FakeFoundry(answer(), answer())
        agent, routed = agent_for(fake)
        result = agent.run(invoice())
        self.assertEqual((result.decision, result.independently_verified), ("passed", True))
        self.assertEqual(fake.calls, ["low", "low"])
        self.assertEqual([r.tier_used for r in routed], ["low", "low"])

    def test_high_tier_run_both_evaluations_routed_high(self):
        fake = FakeFoundry(answer(4), answer(4))
        agent, routed = agent_for(fake)
        result = agent.run(invoice(4))
        self.assertEqual(result.decision, "passed")
        self.assertEqual(fake.calls, ["high", "high"])
        self.assertEqual([r.decision.reasons for r in routed], [("MANY_LINES",)] * 2)

    def test_each_evaluation_routes_independently(self):
        fake = FakeFoundry(answer(), answer())
        agent, routed = agent_for(fake)
        agent.run(invoice())
        self.assertEqual(len(routed), 2)
        self.assertIsNot(routed[0], routed[1])
        self.assertEqual(len(routed[0].attempts), 1)

    def test_related_invoices_route_high(self):
        rel = [{"invoice_id": f"R{i}", "po_number": "PO-1"} for i in range(2)]
        fake = FakeFoundry(answer(), answer())
        agent_for(fake)[0].run(invoice(related_invoices=rel))
        self.assertEqual(fake.calls, ["high", "high"])

    def test_one_fallback_per_evaluation_and_four_call_maximum(self):
        fake = FakeFoundry("not json", answer(), {"invoice_id": "INV-TEST"}, answer(), answer())
        agent, routed = agent_for(fake)
        result = agent.run(invoice())
        self.assertEqual(fake.calls, ["low", "high", "low", "high"])
        self.assertEqual(result.decision, "passed")
        self.assertEqual([r.escalated for r in routed], [True, True])
        self.assertEqual(len(fake.script), 1)  # fifth item never consumed

    def test_agreement_after_fallback_still_compared_not_assumed(self):
        # Evaluation 1 falls back and returns A; evaluation 2 is a clean low answer B != A.
        fake = FakeFoundry("garbage", answer(), answer(explanation="Different."))
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(fake.calls, ["low", "high", "low"])
        self.assertEqual(result.decision, "needs_review")
        self.assertIn("did not agree", result.explanation)

    def test_disagreement_holds_for_review(self):
        fake = FakeFoundry(answer(), answer(severity="low"))
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual((result.decision, result.independently_verified), ("needs_review", False))

    def test_invalid_structured_output_everywhere_holds(self):
        fake = FakeFoundry("nope", "still nope")
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(fake.calls, ["low", "high"])  # no third call

    def test_unknown_variance_code_escalates_then_holds_if_still_invalid(self):
        bad = answer(decision="flagged", variances=[
            {"code": "made_up_code", "description": "d", "severity": "low"}])
        fake = FakeFoundry(bad, bad)
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(fake.calls, ["low", "high"])
        self.assertEqual(result.decision, "needs_review")

    def test_valid_variance_code_is_kept(self):
        flagged = answer(
            decision="flagged", severity="medium", calculated_total="10.00",
            variances=[{"code": "total_mismatch", "description": "Total differs",
                        "expected": "10.00", "actual": "20.00", "amount": "10.00",
                        "severity": "medium"}],
        )
        invoice_rec = invoice(stated_total="20.00")
        fake = FakeFoundry(flagged, flagged)
        result = agent_for(fake)[0].run(invoice_rec)
        self.assertEqual(fake.calls, ["low", "low"])
        self.assertEqual(result.decision, "flagged")

    def test_arithmetic_validation_still_applies(self):
        wrong = answer(calculated_total="999.00")
        result = agent_for(FakeFoundry(wrong, wrong))[0].run(invoice())
        self.assertEqual((result.decision, result.independently_verified), ("flagged", False))

    def test_model_passing_with_variances_is_not_accepted(self):
        bad = answer(variances=[{"code": "price_mismatch", "description": "d", "severity": "low"}])
        fake = FakeFoundry(bad, bad, bad, bad)
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(fake.calls, ["low", "high", "low", "high"])  # the four-call maximum


class FailureTests(unittest.TestCase):
    def test_errors_hold_and_never_switch_models(self):
        errors = [
            FoundryTimeoutError("t"),
            FoundryRequestError("auth", status_code=401),
            FoundryRequestError("rate", status_code=429),
            FoundryRequestError("server", status_code=500),
        ]
        for err in errors:
            fake = FakeFoundry(err, answer(), answer())
            result = agent_for(fake)[0].run(invoice())
            self.assertEqual(result.decision, "needs_review", str(err))
            self.assertEqual(fake.calls, ["low"], str(err))

    def test_error_in_second_evaluation_holds_after_two_calls(self):
        fake = FakeFoundry(answer(), FoundryTimeoutError("t"), answer())
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(fake.calls, ["low", "low"])

    def test_error_on_fallback_call_holds(self):
        fake = FakeFoundry("bad", FoundryRequestError("x", status_code=500))
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(fake.calls, ["low", "high"])

    def test_empty_output_error_falls_back_once(self):
        fake = FakeFoundry(FoundryOutputError("no text"), answer(), answer())
        result = agent_for(fake)[0].run(invoice())
        self.assertEqual(result.decision, "passed")
        self.assertEqual(fake.calls, ["low", "high", "low"])

    def test_evidence_gaps_never_bypassed_by_routing(self):
        # Missing PO evidence is held before any model call.
        fake = FakeFoundry(answer(), answer())
        result = agent_for(fake)[0].run(invoice(po=None))
        self.assertEqual((result.decision, fake.calls), ("needs_review", []))


class AdapterTests(unittest.TestCase):
    def test_non_json_input_logs_missing_signals_and_goes_low(self):
        fake = FakeFoundry(answer())
        client = RoutedPrebillClient(ModelRouter(fake))
        with self.assertLogs("integrations.azure_foundry.prebill", logging.WARNING) as logs:
            client.complete_json("s", "not json", purpose="prebill")
        self.assertEqual(fake.calls, ["low"])
        self.assertIn("signals unavailable", "\n".join(logs.output))

    def test_explicit_high_flag_still_works_without_signals(self):
        fake = FakeFoundry(answer())
        RoutedPrebillClient(ModelRouter(fake)).complete_json(
            "s", "not json", purpose="x", requires_high_reasoning=True
        )
        self.assertEqual(fake.calls, ["high"])

    def test_logs_contain_no_invoice_data(self):
        fake = FakeFoundry(answer(), answer())
        with self.assertLogs("integrations.azure_foundry", logging.DEBUG) as logs:
            agent_for(fake)[0].run(invoice())
        self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertNotIn("INV-TEST", "\n".join(logs.output))


class FactoryTests(unittest.TestCase):
    def setUp(self):
        prebill_module.reset_prebill_client_cache()
        self.addCleanup(prebill_module.reset_prebill_client_cache)

    def test_client_built_once_and_shared(self):
        settings = types.SimpleNamespace(
            endpoint="https://x/", api_key="k", high_deployment="h", low_deployment="l"
        )
        with mock.patch.object(prebill_module, "_load_settings", return_value=settings) as load, \
             mock.patch.object(prebill_module, "FoundryClient") as fc:
            first = prebill_module.get_prebill_client()
            agent = LLMPrebillAgent()
            second = prebill_module.get_prebill_client()
        self.assertIs(first, second)
        self.assertIsInstance(first, RoutedPrebillClient)
        self.assertEqual((load.call_count, fc.call_count), (1, 1))
        self.assertIsNone(agent.client)  # agent does not build anything per run

    def test_falls_back_to_existing_client_when_foundry_not_configured(self):
        sentinel = object()
        with mock.patch.object(prebill_module, "_load_settings", return_value=None), \
             mock.patch("agents.collections.llm_client.get_client", return_value=sentinel):
            self.assertIs(prebill_module.get_prebill_client(), sentinel)

    def test_partial_configuration_fails_clearly(self):
        class Boom(RuntimeError):
            pass

        def loader():
            raise Boom("missing")

        fake_config = types.ModuleType("app.config")
        fake_config.FoundryConfigurationError = Boom
        fake_config.get_foundry_settings = loader
        env = {"AZURE_AI_FOUNDRY_ENDPOINT": "https://x"}
        with mock.patch.dict(sys.modules, {"app.config": fake_config}), \
             mock.patch.dict("os.environ", env, clear=False):
            with self.assertRaises(Boom):
                prebill_module._load_settings()

    def test_no_foundry_variables_means_not_configured(self):
        class Boom(RuntimeError):
            pass

        def loader():
            raise Boom("missing")

        fake_config = types.ModuleType("app.config")
        fake_config.FoundryConfigurationError = Boom
        fake_config.get_foundry_settings = loader
        import os
        cleaned = {k: v for k, v in os.environ.items() if not k.startswith("AZURE_AI_FOUNDRY_")}
        with mock.patch.dict(sys.modules, {"app.config": fake_config}), \
             mock.patch.dict("os.environ", cleaned, clear=True):
            self.assertIsNone(prebill_module._load_settings())

    def test_settings_unavailable_import_means_not_configured(self):
        with mock.patch.dict(sys.modules, {"app.config": None}):
            self.assertIsNone(prebill_module._load_settings())


if __name__ == "__main__":
    unittest.main()
