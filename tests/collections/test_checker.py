"""Tests for independently verifying collections figures."""

import unittest
from datetime import date
from decimal import Decimal

from agents.collections.checker import (
    CheckerInputError,
    InvoiceFacts,
    check_account_assessment,
    check_group_dso,
)
from agents.collections.schemas import (
    AccountAssessment,
    AgeingBucket,
    CheckStatus,
    GroupDSO,
    InvoiceAgeing,
)


class CollectionsCheckerTests(unittest.TestCase):
    def make_assessment(self, **overrides):
        values = {
            "customer_id": "CUST-1",
            "as_of_date": date(2026, 12, 1),
            "invoices": [
                InvoiceAgeing(
                    invoice_id="INV-1",
                    days_overdue=31,
                    ageing_bucket=AgeingBucket.DAYS_31_60,
                    amount_outstanding=Decimal("100.00"),
                )
            ],
            "total_outstanding": Decimal("100.00"),
            "dso_days": Decimal("36.50"),
            "risk_score": 50,
            "next_action": "reminder",
            "reason": "Payment is overdue.",
            "calculation_working": "100 / 1000 * 365 = 36.5",
            "confidence": 0.95,
        }
        values.update(overrides)
        return AccountAssessment(**values)

    def test_verifies_matching_invoice_and_dso_figures(self):
        result = check_account_assessment(
            self.make_assessment(),
            {"INV-1": InvoiceFacts(date(2026, 10, 31), Decimal("100.00"))},
            Decimal("1000.00"),
        )
        self.assertEqual(result.status, CheckStatus.VERIFIED)
        self.assertEqual(result.issues, ())

    def test_flags_incorrect_ageing_and_amounts(self):
        assessment = self.make_assessment(
            invoices=[
                InvoiceAgeing(
                    invoice_id="INV-1",
                    days_overdue=30,
                    ageing_bucket=AgeingBucket.DAYS_1_30,
                    amount_outstanding=Decimal("90.00"),
                )
            ]
        )
        result = check_account_assessment(
            assessment,
            {"INV-1": InvoiceFacts(date(2026, 10, 31), Decimal("100.00"))},
            Decimal("1000.00"),
        )
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertIn("INV-1:days_overdue", result.issues)
        self.assertIn("INV-1:ageing_bucket", result.issues)
        self.assertIn("INV-1:amount_outstanding", result.issues)

    def test_flags_missing_invoices_and_wrong_account_totals(self):
        assessment = self.make_assessment(total_outstanding=Decimal("50.00"))
        result = check_account_assessment(
            assessment,
            {
                "INV-1": InvoiceFacts(date(2026, 10, 31), Decimal("100.00")),
                "INV-2": InvoiceFacts(date(2026, 11, 1), Decimal("25.00")),
            },
            Decimal("1000.00"),
        )
        self.assertIn("missing_invoice", result.issues)
        self.assertIn("total_outstanding", result.issues)

    def test_zero_sales_with_outstanding_balance_fails_closed(self):
        result = check_account_assessment(
            self.make_assessment(dso_days=Decimal("0")),
            {"INV-1": InvoiceFacts(date(2026, 10, 31), Decimal("100.00"))},
            Decimal("0"),
        )
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertIn("dso_unverifiable_zero_credit_sales", result.issues)

    def test_rejects_invalid_source_amount(self):
        with self.assertRaises(CheckerInputError):
            check_account_assessment(
                self.make_assessment(),
                {"INV-1": InvoiceFacts(date(2026, 10, 31), Decimal("-1"))},
                Decimal("1000.00"),
            )

    def test_rejects_invalid_amount_on_unreported_source_invoice(self):
        with self.assertRaises(CheckerInputError):
            check_account_assessment(
                self.make_assessment(),
                {
                    "INV-1": InvoiceFacts(date(2026, 10, 31), Decimal("100.00")),
                    "INV-2": InvoiceFacts(date(2026, 11, 1), Decimal("-1.00")),
                },
                Decimal("1000.00"),
            )

    def test_checks_group_dso_against_source_total(self):
        assessment = GroupDSO(
            region="North",
            as_of_date=date(2026, 12, 1),
            total_outstanding=Decimal("200.00"),
            credit_sales_365d=Decimal("2000.00"),
            dso_days=Decimal("36.50"),
            calculation_working="200 / 2000 * 365 = 36.5",
            confidence=0.95,
        )
        result = check_group_dso(
            assessment,
            {"INV-1": Decimal("100.00"), "INV-2": Decimal("100.00")},
            Decimal("2000.00"),
        )
        self.assertEqual(result.status, CheckStatus.VERIFIED)

    def test_group_dso_rejects_mismatched_source_sales(self):
        assessment = GroupDSO(
            region="North",
            as_of_date=date(2026, 12, 1),
            total_outstanding=Decimal("200.00"),
            credit_sales_365d=Decimal("2000.00"),
            dso_days=Decimal("36.50"),
            calculation_working="200 / 2000 * 365 = 36.5",
            confidence=0.95,
        )
        result = check_group_dso(
            assessment,
            {"INV-1": Decimal("200.00")},
            Decimal("2500.00"),
        )
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertIn("credit_sales_365d", result.issues)
        self.assertIn("dso_days", result.issues)

    def test_group_dso_rejects_invalid_source_invoice_balance(self):
        assessment = GroupDSO(
            region="North",
            as_of_date=date(2026, 12, 1),
            total_outstanding=Decimal("200.00"),
            credit_sales_365d=Decimal("2000.00"),
            dso_days=Decimal("36.50"),
            calculation_working="200 / 2000 * 365 = 36.5",
            confidence=0.95,
        )
        with self.assertRaises(CheckerInputError):
            check_group_dso(
                assessment,
                {"INV-1": Decimal("-200.00")},
                Decimal("2000.00"),
            )


if __name__ == "__main__":
    unittest.main()
