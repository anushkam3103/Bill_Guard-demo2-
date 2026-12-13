"""Guard tests for the definitions used by the independent sweep checker."""

import unittest
from datetime import date
from decimal import Decimal

from agents.collections.schemas import AgeingBucket
from agents.collections.sweep_agent import (
    SYSTEM_PROMPT,
    CollectionsSweepAgent,
    GroupSweepRequest,
)


class SweepPromptTests(unittest.TestCase):
    def test_prompt_names_every_allowed_bucket(self):
        for bucket in AgeingBucket:
            with self.subTest(bucket=bucket):
                self.assertIn(bucket.value, SYSTEM_PROMPT)

    def test_prompt_defines_the_dso_formula_used_by_the_checker(self):
        self.assertIn("multiplied by 365", SYSTEM_PROMPT)

    def test_prompt_says_not_to_invent_an_undefined_dso(self):
        self.assertIn("DSO cannot be calculated", SYSTEM_PROMPT)
        self.assertIn("do not invent a value", SYSTEM_PROMPT)

    def test_group_prompt_does_not_ask_the_model_for_check_status(self):
        request = GroupSweepRequest(
            region="North",
            as_of_date=date(2026, 5, 10),
            invoices=[],
            credit_sales_365d=Decimal("1000.00"),
        )
        prompt = CollectionsSweepAgent._build_group_user_prompt(request)
        self.assertNotIn("check_status", prompt)


if __name__ == "__main__":
    unittest.main()
