"""MCP tool for retrieving payment history."""

from typing import Any

from mcp.server import FastMCP

from .backend_client import (
    READ_ONLY_ANNOTATIONS,
    BillGuardAPI,
    call_tool,
)


def register_payment_tool(server: FastMCP, api: BillGuardAPI) -> None:
    @server.tool(annotations=READ_ONLY_ANNOTATIONS)
    async def get_payment_history(invoice_id: str) -> dict[str, Any]:
        """Get all payments for an invoice by invoice_id."""
        return await call_tool(api.get_payment_history(invoice_id))
