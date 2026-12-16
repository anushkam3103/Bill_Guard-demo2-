"""MCP tool for retrieving an invoice."""

from typing import Any

from mcp.server import FastMCP

from .backend_client import (
    READ_ONLY_ANNOTATIONS,
    BillGuardAPI,
    call_tool,
)


def register_invoice_tool(server: FastMCP, api: BillGuardAPI) -> None:
    @server.tool(annotations=READ_ONLY_ANNOTATIONS)
    async def get_invoice(invoice_id: str) -> dict[str, Any]:
        """Get invoice details by invoice_id."""
        return await call_tool(api.get_invoice(invoice_id))
