"""MCP tool for retrieving shipment details attached to an invoice."""

from typing import Any

from mcp.server import FastMCP

from .backend_client import (
    READ_ONLY_ANNOTATIONS,
    BillGuardAPI,
    call_tool,
)


def register_shipment_tool(server: FastMCP, api: BillGuardAPI) -> None:
    @server.tool(annotations=READ_ONLY_ANNOTATIONS)
    async def get_shipment(invoice_id: str) -> dict[str, Any]:
        """Get the shipment attached to an invoice, using its invoice_id."""
        return await call_tool(api.get_shipment(invoice_id))
