"""MCP tool for running the existing Pre-Bill validation."""

from typing import Any

from mcp.server import MCPServer

from .backend_client import BillGuardAPI, call_tool


def register_prebill_tool(server: MCPServer, api: BillGuardAPI) -> None:
    @server.tool()
    async def validate_invoice(invoice_id: str) -> dict[str, Any]:
        """Run and save the existing Pre-Bill validation for an invoice."""
        return await call_tool(api.validate_invoice(invoice_id))
