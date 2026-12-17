"""Mocked tests for routing rules, the router, fallback and failure handling."""

import json
import logging
import unittest

from integrations.azure_foundry import (
    ComplexitySignals,
    FoundryOutputError,
    FoundryRequestError,
    FoundryTimeoutError,
    ModelRouter,
    RoutingThresholds,
    decide_tier,
    prebill_output_problem,
    signals_from_record,
)
from integrations.azure_foundry.client import FoundryResult
from integrations.azure_foundry.routing import (
    EXPLICIT_HIGH_COMPLEXITY,
    MANY_LINES,
    MANY_RELATED_INVOICES,
    MULTIPLE_EVIDENCE_GAPS,
    UNMATCHED_LINES,
)

SECRET_TEXT = "ACME-CONFIDENTIAL-INVOICE-777"


def sig(lines=1, related=0, gaps=0, unmatched=0):
    return ComplexitySignals(lines, related, gaps, unmatched)


def record(lines=1, related=0, shipment=True, acceptance=True, received=True, unmatched=0):
    po_lines = [{"po_line_id": f"L{i}"} for i in range(lines)]
    inv_lines = [{"po_line_id": f"L{i}"} for i in range(lines)]
    for i in range(unmatched):
        inv_lines[i] = {"po_line_id": f"X{i}"}
    return {
        "invoice_id": "INV-1",
        "lines": inv_lines,
        "po": {"lines": po_lines},
        "shipment": {"shipment_id": "S"} if shipment else None,
        "acceptance": {"acceptance_id": "A"} if acceptance else None,
        "acceptance_received": received,
        "related_invoices": [{"invoice_id": f"R{i}"} for i in range(related)],
    }


def good_answer(**over):
    base = {
        "invoice_id": "INV-1",
        "decision": "flagged",
        "severity": "medium",
        "explanation": "x",
        "variances": [],
        "draft_fix": "fix",
        "calculated_total": "10.00",
        "calculation_working": "1 x 10 = 10",
        "confidence": 0.5,
        "independently_verified": False,
    }
    base.update(over)
    return base


class DecisionTests(unittest.TestCase):
    def test_simple_goes_low(self):
        d = decide_tier(sig())
        self.assertEqual((d.tier, d.reasons), ("low", ()))

    def test_boundaries_stay_low(self):
        d = decide_tier(sig(lines=3, related=1, gaps=1, unmatched=0))
        self.assertEqual(d.tier, "low")

    def test_each_rule_alone(self):
        cases = {
            MANY_LINES: sig(lines=4),
            MANY_RELATED_INVOICES: sig(related=2),
            MULTIPLE_EVIDENCE_GAPS: sig(gaps=2),
            UNMATCHED_LINES: sig(unmatched=1),
        }
        for reason, signals in cases.items():
            d = decide_tier(signals)
            self.assertEqual((d.tier, d.reasons), ("high", (reason,)), reason)

    def test_explicit_high(self):
        d = decide_tier(sig(), requires_high_reasoning=True)
        self.assertEqual((d.tier, d.reasons), ("high", (EXPLICIT_HIGH_COMPLEXITY,)))

    def test_multiple_reasons_all_reported(self):
        d = decide_tier(sig(lines=9, related=5, gaps=3, unmatched=2), requires_high_reasoning=True)
        self.assertEqual(
            d.reasons,
            (EXPLICIT_HIGH_COMPLEXITY, MANY_LINES, MANY_RELATED_INVOICES,
             MULTIPLE_EVIDENCE_GAPS, UNMATCHED_LINES),
        )

    def test_no_signals_means_low(self):
        self.assertEqual(decide_tier(None).tier, "low")
        self.assertEqual(decide_tier(None, requires_high_reasoning=True).tier, "high")

    def test_custom_thresholds(self):
        t = RoutingThresholds(max_lines=1)
        self.assertEqual(decide_tier(sig(lines=2), thresholds=t).tier, "high")

    def test_deterministic(self):
        s = sig(lines=5, gaps=2)
        self.assertEqual(decide_tier(s), decide_tier(s))


class SignalExtractionTests(unittest.TestCase):
    def test_plain_record(self):
        self.assertEqual(signals_from_record(record()), sig(1, 0, 0, 0))

    def test_counts(self):
        s = signals_from_record(record(lines=5, related=3, unmatched=2))
        self.assertEqual((s.lines, s.related_invoices, s.unmatched_lines), (5, 3, 2))

    def test_gaps_counted_once_each(self):
        self.assertEqual(signals_from_record(record(shipment=False)).evidence_gaps, 1)
        # Missing acceptance AND received=False is one gap, not two.
        self.assertEqual(
            signals_from_record(record(acceptance=False, received=False)).evidence_gaps, 1
        )
        self.assertEqual(signals_from_record(record(received=False)).evidence_gaps, 1)
        self.assertEqual(
            signals_from_record(record(shipment=False, acceptance=False)).evidence_gaps, 2
        )

    def test_missing_po_is_a_gap_and_all_lines_unmatched(self):
        r = record(lines=2)
        r["po"] = None
        s = signals_from_record(r)
        self.assertEqual((s.evidence_gaps, s.unmatched_lines), (1, 2))

    def test_malformed_never_raises(self):
        s = signals_from_record({"lines": "oops", "related_invoices": 5, "po": []})
        self.assertEqual((s.lines, s.related_invoices), (0, 0))
        signals_from_record({"lines": [None, 3]})


class FakeClient:
    """Stands in for FoundryClient.respond; scripted per call."""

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


class StatusError(FoundryRequestError):
    pass


def validator(data):
    return prebill_output_problem(data, "INV-1")


class RouterTests(unittest.TestCase):
    def route(self, client, signals=None, **kw):
        return ModelRouter(client).route_json(
            "sys", "user", purpose="prebill",
            signals=signals or sig(), validator=validator, **kw
        )

    def test_simple_uses_low_only(self):
        c = FakeClient(good_answer())
        r = self.route(c)
        self.assertEqual((c.calls, r.tier_used, r.escalated), (["low"], "low", False))
        self.assertEqual(r.attempts[0].outcome, "ok")

    def test_complex_goes_straight_to_high(self):
        c = FakeClient(good_answer())
        r = self.route(c, signals=sig(lines=4))
        self.assertEqual((c.calls, r.tier_used, r.escalated), (["high"], "high", False))
        self.assertEqual(r.decision.reasons, (MANY_LINES,))

    def test_explicit_high(self):
        c = FakeClient(good_answer())
        self.route(c, requires_high_reasoning=True)
        self.assertEqual(c.calls, ["high"])

    def test_fallback_on_invalid_json(self):
        c = FakeClient("not json at all", good_answer())
        r = self.route(c)
        self.assertEqual((c.calls, r.escalated, r.escalation_reason), (["low", "high"], True, "OUTPUT_UNUSABLE"))
        self.assertEqual([a.outcome for a in r.attempts], ["OUTPUT_UNUSABLE", "ok"])

    def test_fallback_on_empty_or_incomplete_output(self):
        c = FakeClient(FoundryOutputError("model returned no text"), good_answer())
        r = self.route(c)
        self.assertEqual((c.calls, r.escalated), (["low", "high"], True))

    def test_fallback_on_each_validator_problem(self):
        bad = {
            "SCHEMA_INVALID": {"invoice_id": "INV-1"},
            "WRONG_INVOICE_ID": good_answer(invoice_id="INV-9"),
            "PASSED_WITH_VARIANCES": good_answer(
                decision="passed",
                variances=[{"code": "price_mismatch", "description": "d", "severity": "low"}],
            ),
            "NO_CALCULATION_WORKING": good_answer(calculation_working="  "),
        }
        for problem, answer in bad.items():
            c = FakeClient(answer, good_answer())
            r = self.route(c)
            self.assertEqual((c.calls, r.escalation_reason), (["low", "high"], problem), problem)

    def test_unknown_decision_and_variance_code_are_schema_problems(self):
        for answer in (
            good_answer(decision="approved"),
            good_answer(variances=[{"code": "made_up", "description": "d", "severity": "low"}]),
        ):
            self.assertEqual(prebill_output_problem(answer, "INV-1"), "SCHEMA_INVALID")

    def test_needs_review_without_working_is_usable(self):
        a = good_answer(decision="needs_review", calculation_working="")
        self.assertIsNone(prebill_output_problem(a, "INV-1"))

    def test_only_one_fallback_even_if_high_is_also_unusable(self):
        c = FakeClient("bad", good_answer(invoice_id="INV-9"))
        r = self.route(c)
        self.assertEqual(c.calls, ["low", "high"])
        self.assertEqual(r.unresolved_problem, "WRONG_INVOICE_ID")

    def test_high_returning_non_json_raises_without_third_call(self):
        c = FakeClient("bad", "still bad")
        with self.assertRaises(FoundryOutputError):
            self.route(c)
        self.assertEqual(c.calls, ["low", "high"])

    def test_high_routed_bad_output_is_not_retried(self):
        c = FakeClient("bad")
        with self.assertRaises(FoundryOutputError):
            self.route(c, signals=sig(lines=9))
        self.assertEqual(c.calls, ["high"])

    def test_no_switch_on_request_errors(self):
        errors = [
            FoundryTimeoutError("t"),
            FoundryRequestError("auth", status_code=401),
            FoundryRequestError("forbidden", status_code=403),
            FoundryRequestError("rate", status_code=429),
            FoundryRequestError("server", status_code=500),
            FoundryRequestError("conn"),
        ]
        for err in errors:
            c = FakeClient(err, good_answer())
            with self.assertRaises(FoundryRequestError):
                self.route(c)
            self.assertEqual(c.calls, ["low"], str(err))

    def test_high_request_error_after_fallback_propagates(self):
        c = FakeClient("bad", FoundryTimeoutError("t"), good_answer())
        with self.assertRaises(FoundryTimeoutError):
            self.route(c)
        self.assertEqual(c.calls, ["low", "high"])

    def test_self_reported_confidence_is_ignored(self):
        for conf in (0.0, 1.0):
            c = FakeClient(good_answer(confidence=conf))
            r = self.route(c)
            self.assertEqual((c.calls, r.escalated), (["low"], False), conf)

    def test_no_validator_accepts_any_json_object(self):
        c = FakeClient({"anything": 1})
        r = ModelRouter(c).route_json("s", "u", purpose="p", signals=sig())
        self.assertEqual((r.data, c.calls), ({"anything": 1}, ["low"]))

    def test_logs_contain_no_prompt_or_invoice_data_or_secrets(self):
        c = FakeClient(good_answer(), "bad", good_answer())
        router = ModelRouter(c)
        with self.assertLogs("integrations.azure_foundry.router", logging.DEBUG) as logs:
            router.route_json(SECRET_TEXT, SECRET_TEXT, purpose="prebill", signals=sig(),
                              validator=validator)
            router.route_json(SECRET_TEXT, SECRET_TEXT, purpose="prebill", signals=sig(),
                              validator=validator)
        text = "\n".join(logs.output)
        self.assertNotIn(SECRET_TEXT, text)
        self.assertIn("tier=low", text)
        self.assertIn("escalating low->high", text)


if __name__ == "__main__":
    unittest.main()
