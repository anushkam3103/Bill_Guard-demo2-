"""Tests for passing completed collection actions into sweep requests."""

import unittest
from datetime import date
from decimal import Decimal

from agents.collections.collections_runner import CollectionsRunner
from agents.collections.schemas import ActionType
from agents.collections.sweep_agent import (
    SYSTEM_PROMPT,
    CompletedStep,
    CollectionsSweepAgent,
    CustomerSweepRequest,
    SweepInvoice,
)


def build_request(
    completed_steps: list[CompletedStep] | None = None,
) -> CustomerSweepRequest:
    return CustomerSweepRequest(
        customer_id="CUST-1",
        region="North",
        as_of_date=date(2026, 5, 10),
        invoices=[
            SweepInvoice(
                invoice_id="INV-1",
                due_date=date(2026, 4, 1),
                amount_outstanding=Decimal("80.00"),
            )
        ],
        credit_sales_365d=Decimal("100.00"),
        completed_steps=completed_steps or [],
    )


class StepMemoryTests(unittest.TestCase):
    def test_request_defaults_to_no_completed_steps(self):
        request = build_request()

        self.assertEqual(request.completed_steps, [])

    def test_user_prompt_includes_completed_steps(self):
        request = build_request(
            [CompletedStep(invoice_id="INV-1", action=ActionType.REMINDER)]
        )

        prompt = CollectionsSweepAgent._build_user_prompt(request)

        self.assertIn("completed_steps", prompt)
        self.assertIn("reminder", prompt)

    def test_system_prompt_explains_step_memory_and_ladder(self):
        for expected in (
            "completed_steps",
            "firm_reminder",
            "escalation",
            "call_task",
            "Never choose an action that appears in completed_steps",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, SYSTEM_PROMPT)

    def test_completed_steps_keep_action_order(self):
        steps = CollectionsRunner._completed_steps_from_memory(
            ["INV-1:reminder", "INV-1:firm_reminder"], {"INV-1"}
        )

        self.assertEqual(
            [step.action for step in steps],
            [ActionType.REMINDER, ActionType.FIRM_REMINDER],
        )

    def test_completed_steps_for_closed_invoice_are_dropped(self):
        steps = CollectionsRunner._completed_steps_from_memory(
            ["INV-9:reminder"], {"INV-1"}
        )

        self.assertEqual(steps, [])

    def test_unreadable_memory_entries_are_skipped(self):
        steps = CollectionsRunner._completed_steps_from_memory(
            ["INV-1:not_a_real_action", "garbage", "INV-1:reminder"],
            {"INV-1"},
        )

        self.assertEqual(
            [step.action for step in steps],
            [ActionType.REMINDER],
        )

    def test_empty_memory_returns_no_completed_steps(self):
        steps = CollectionsRunner._completed_steps_from_memory([], {"INV-1"})

        self.assertEqual(steps, [])


if __name__ == "__main__":
    unittest.main()
