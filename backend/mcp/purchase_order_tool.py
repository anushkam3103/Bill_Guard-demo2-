"""MCP tool for retrieving a purchase order."""

from typing import Any

from mcp.server import MCPServer

from .backend_client import (
    READ_ONLY_ANNOTATIONS,
    BillGuardAPI,
    call_tool,
)


def register_purchase_order_tool(server: MCPServer, api: BillGuardAPI) -> None:
    @server.tool(annotations=READ_ONLY_ANNOTATIONS)
    async def get_purchase_order(po_number: str) -> dict[str, Any]:
        """Get purchase order details by po_number."""
        return await call_tool(api.get_purchase_order(po_number))
