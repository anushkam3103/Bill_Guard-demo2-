"""Tests for safe collections sweep outcomes."""

import unittest
from datetime import date
from decimal import Decimal

from agents.collections.llm_client import FakeLLMClient, LLMError, LLMOutputError
from agents.collections.schemas import ActionType, CheckStatus
from agents.collections.sweep_agent import (
    CollectionsSweepAgent,
    CustomerSweepRequest,
    GroupSweepRequest,
)


def valid_assessment(**overrides):
    result = {
        "customer_id": "CUST-1",
        "region": "North",
        "as_of_date": "2026-12-01",
        "invoices": [
            {
                "invoice_id": "INV-1",
                "days_overdue": 31,
                "ageing_bucket": "31-60",
                "amount_outstanding": "100.00",
            }
        ],
        "total_outstanding": "100.00",
        "dso_days": "36.50",
        "risk_score": 50,
        "next_action": "reminder",
        "reason": "The invoice is overdue.",
        "calculation_working": "100 / 1000 * 365 = 36.5",
        "confidence": 0.95,
    }
    result.update(overrides)
    return result


def valid_request(**overrides):
    values = {
        "customer_id": "CUST-1",
        "region": "North",
        "as_of_date": date(2026, 12, 1),
        "invoices": [
            {
                "invoice_id": "INV-1",
                "due_date": date(2026, 10, 31),
                "amount_outstanding": Decimal("100.00"),
            }
        ],
        "credit_sales_365d": Decimal("1000.00"),
        "historical_avg_days_to_pay": Decimal("45"),
    }
    values.update(overrides)
    return CustomerSweepRequest(**values)


def valid_group_assessment(**overrides):
    result = {
        "region": "North",
        "as_of_date": "2026-12-01",
        "total_outstanding": "200.00",
        "credit_sales_365d": "2000.00",
        "dso_days": "36.50",
        "calculation_working": "200 / 2000 * 365 = 36.5",
        "confidence": 0.95,
    }
    result.update(overrides)
    return result


def valid_group_request(**overrides):
    values = {
        "region": "North",
        "as_of_date": date(2026, 12, 1),
        "invoices": [
            {
                "customer_id": "CUST-1",
                "region": "North",
                "invoice_id": "INV-1",
                "amount_outstanding": Decimal("100.00"),
            },
            {
                "customer_id": "CUST-2",
                "region": "North",
                "invoice_id": "INV-2",
                "amount_outstanding": Decimal("100.00"),
            },
        ],
        "credit_sales_365d": Decimal("2000.00"),
    }
    values.update(overrides)
    return GroupSweepRequest(**values)


class FailingLLMClient:
    def complete_json(self, system_prompt, user_prompt, purpose="unspecified"):
        raise LLMError("Model is unavailable after retries")


class InvalidJsonThenValidClient:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def complete_json(self, system_prompt, user_prompt, purpose="unspecified"):
        self.calls += 1
        if self.calls == 1:
            raise LLMOutputError("Model did not return valid JSON")
        return self.response


class CollectionsSweepAgentTests(unittest.TestCase):
    def test_returns_verified_assessment(self):
        agent = CollectionsSweepAgent(FakeLLMClient([valid_assessment()]))
        outcome = agent.assess_customer(valid_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertEqual(outcome.assessment.next_action, ActionType.REMINDER)

    def test_failed_independent_check_requires_review(self):
        response = valid_assessment(total_outstanding="99.00")
        client = FakeLLMClient([response])
        agent = CollectionsSweepAgent(client)
        outcome = agent.assess_customer(valid_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.next_action, ActionType.HUMAN_REVIEW)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.FAILED)
        self.assertIn("total_outstanding", outcome.escalation.reason)
        self.assertEqual(len(client.calls), 2)

    def test_low_confidence_requires_review(self):
        agent = CollectionsSweepAgent(
            FakeLLMClient([valid_assessment(confidence=0.5)])
        )
        outcome = agent.assess_customer(valid_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.next_action, ActionType.HUMAN_REVIEW)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)

    def test_model_failure_returns_explicit_escalation(self):
        outcome = CollectionsSweepAgent(FailingLLMClient()).assess_customer(valid_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertIsNone(outcome.assessment)
        self.assertIn("human review", outcome.escalation.reason)

    def test_invalid_model_output_returns_explicit_escalation(self):
        client = FakeLLMClient([{"unexpected": "shape"}])
        agent = CollectionsSweepAgent(client)
        outcome = agent.assess_customer(valid_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertIsNone(outcome.assessment)
        self.assertIn("invalid", outcome.escalation.reason)
        self.assertEqual(len(client.calls), 2)

    def test_invalid_model_output_is_retried_once(self):
        client = FakeLLMClient([{"unexpected": "shape"}, valid_assessment()])
        outcome = CollectionsSweepAgent(client).assess_customer(valid_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertEqual(len(client.calls), 2)

    def test_invalid_json_response_is_retried_once(self):
        client = InvalidJsonThenValidClient(valid_assessment())
        outcome = CollectionsSweepAgent(client).assess_customer(valid_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertEqual(client.calls, 2)

    def test_checker_failure_is_retried_once(self):
        client = FakeLLMClient(
            [
                valid_assessment(total_outstanding="99.00"),
                valid_assessment(),
            ]
        )
        outcome = CollectionsSweepAgent(client).assess_customer(valid_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertEqual(len(client.calls), 2)

    def test_mismatched_customer_is_not_accepted(self):
        agent = CollectionsSweepAgent(
            FakeLLMClient([valid_assessment(customer_id="CUST-OTHER")])
        )
        outcome = agent.assess_customer(valid_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.next_action, ActionType.HUMAN_REVIEW)
        self.assertIn("customer_id_mismatch", outcome.escalation.reason)

    def test_duplicate_invoice_input_is_rejected(self):
        with self.assertRaises(ValueError):
            valid_request(
                invoices=[
                    {
                        "invoice_id": "INV-1",
                        "due_date": date(2026, 10, 31),
                        "amount_outstanding": Decimal("100"),
                    },
                    {
                        "invoice_id": "INV-1",
                        "due_date": date(2026, 11, 1),
                        "amount_outstanding": Decimal("50"),
                    },
                ]
            )

    def test_group_assessment_is_independently_verified(self):
        agent = CollectionsSweepAgent(
            FakeLLMClient([valid_group_assessment()])
        )
        outcome = agent.assess_group(valid_group_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)

    def test_group_check_failure_requires_review(self):
        response = valid_group_assessment(total_outstanding="150.00")
        agent = CollectionsSweepAgent(FakeLLMClient([response]))
        outcome = agent.assess_group(valid_group_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.FAILED)
        self.assertIn("total_outstanding", outcome.escalation_reason)

    def test_group_low_confidence_requires_review(self):
        agent = CollectionsSweepAgent(
            FakeLLMClient([valid_group_assessment(confidence=0.5)])
        )
        outcome = agent.assess_group(valid_group_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertIn("confidence", outcome.escalation_reason)

    def test_group_model_failure_requires_review(self):
        outcome = CollectionsSweepAgent(FailingLLMClient()).assess_group(
            valid_group_request()
        )

        self.assertTrue(outcome.needs_human_review)
        self.assertIsNone(outcome.assessment)
        self.assertIn("human review", outcome.escalation_reason)

    def test_group_check_failure_is_retried_once(self):
        client = FakeLLMClient(
            [
                valid_group_assessment(total_outstanding="150.00"),
                valid_group_assessment(),
            ]
        )
        outcome = CollectionsSweepAgent(client).assess_group(valid_group_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertEqual(len(client.calls), 2)

    def test_group_invalid_json_response_is_retried_once(self):
        client = InvalidJsonThenValidClient(valid_group_assessment())
        outcome = CollectionsSweepAgent(client).assess_group(valid_group_request())

        self.assertFalse(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.VERIFIED)
        self.assertEqual(client.calls, 2)

    def test_group_region_mismatch_requires_review(self):
        agent = CollectionsSweepAgent(
            FakeLLMClient([valid_group_assessment(region="South")])
        )
        outcome = agent.assess_group(valid_group_request())

        self.assertTrue(outcome.needs_human_review)
        self.assertEqual(outcome.assessment.check_status, CheckStatus.FAILED)
        self.assertIn("region_mismatch", outcome.escalation_reason)

    def test_duplicate_group_invoice_input_is_rejected(self):
        with self.assertRaises(ValueError):
            valid_group_request(
                invoices=[
                    {
                        "customer_id": "CUST-1",
                        "region": "North",
                        "invoice_id": "INV-1",
                        "amount_outstanding": Decimal("100"),
                    },
                    {
                        "customer_id": "CUST-2",
                        "region": "North",
                        "invoice_id": "INV-1",
                        "amount_outstanding": Decimal("50"),
                    },
                ]
            )

    def test_group_rejects_invoice_from_another_region(self):
        with self.assertRaises(ValueError):
            valid_group_request(
                invoices=[
                    {
                        "customer_id": "CUST-1",
                        "region": "South",
                        "invoice_id": "INV-1",
                        "amount_outstanding": Decimal("100"),
                    }
                ]
            )


if __name__ == "__main__":
    unittest.main()
