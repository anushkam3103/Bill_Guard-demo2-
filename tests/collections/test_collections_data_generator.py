"""Tests for customer-level evaluation split consistency."""

import random
import unittest

from scripts.generate_collections_data import build_group_dso, build_replies


class CollectionsDataGeneratorTests(unittest.TestCase):
    def test_every_reply_uses_its_customers_split(self):
        customer_splits = {"CUST-1": "test", "CUST-2": "dev"}
        open_items = [
            {
                "customer_id": customer_id,
                "invoice_id": f"INV-{index}",
                "invoice_number": f"IN-{index}",
                "due_date": "2026-04-01",
            }
            for index, customer_id in enumerate(customer_splits, start=1)
        ]

        replies = build_replies(open_items, random.Random(42), customer_splits)

        self.assertEqual(len(replies), len(open_items))
        for reply in replies:
            self.assertEqual(reply["split"], customer_splits[reply["customer_id"]])

    def test_group_dso_is_separated_by_customer_split(self):
        customers = [
            {"customer_id": "CUST-1", "region": "North"},
            {"customer_id": "CUST-2", "region": "North"},
        ]
        dso_rows = [
            {
                "customer_id": "CUST-1",
                "total_outstanding": "100.00",
                "credit_sales_365d": "1000.00",
            },
            {
                "customer_id": "CUST-2",
                "total_outstanding": "200.00",
                "credit_sales_365d": "2000.00",
            },
        ]

        rows = build_group_dso(
            customers,
            dso_rows,
            {"CUST-1": "test", "CUST-2": "dev"},
        )

        self.assertEqual(
            {(row["region"], row["split"]) for row in rows},
            {("North", "test"), ("North", "dev")},
        )
        self.assertEqual(
            {row["dso_days"] for row in rows},
            {"36.50"},
        )


if __name__ == "__main__":
    unittest.main()
