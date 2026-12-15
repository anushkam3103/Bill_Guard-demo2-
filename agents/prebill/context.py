"""Prepare repository invoice records for the shared Pre-Bill agent."""

from __future__ import annotations

from typing import Any, Protocol


class InvoiceRepository(Protocol):
    def list_invoices(self, limit: int = 100) -> list[dict[str, Any]]: ...

    def get_invoice(self, invoice_id: str) -> dict[str, Any] | None: ...


def add_related_invoices(
    repository: InvoiceRepository, record: dict[str, Any]
) -> dict[str, Any]:
    """Attach same-PO and duplicate-candidate invoices without labels."""
    related = []
    for summary in repository.list_invoices(limit=500):
        if summary["invoice_id"] == record["invoice_id"]:
            continue
        same_purchase_order = summary["po_number"] == record["po_number"]
        possible_duplicate = (
            summary["customer_id"] == record["customer_id"]
            and summary["invoice_number"] == record["invoice_number"]
        )
        if not same_purchase_order and not possible_duplicate:
            continue

        invoice = repository.get_invoice(summary["invoice_id"])
        if invoice is None:
            continue
        related.append(
            {
                "invoice_id": invoice["invoice_id"],
                "customer_id": invoice["customer_id"],
                "invoice_number": invoice["invoice_number"],
                "invoice_date": invoice["invoice_date"],
                "po_number": invoice["po_number"],
                "lines": invoice["lines"],
            }
        )

    return {**record, "related_invoices": related}
