"""MCP tool for retrieving a customer."""

from typing import Any

from mcp.server import MCPServer

from .backend_client import (
    READ_ONLY_ANNOTATIONS,
    BillGuardAPI,
    call_tool,
)


def register_customer_tool(server: MCPServer, api: BillGuardAPI) -> None:
    @server.tool(annotations=READ_ONLY_ANNOTATIONS)
    async def get_customer(customer_id: str) -> dict[str, Any]:
        """Get customer details by customer_id."""
        return await call_tool(api.get_customer(customer_id))
