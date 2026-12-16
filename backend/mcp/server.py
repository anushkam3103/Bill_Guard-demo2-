"""Start the BillGuard MCP server over stdio."""

from mcp.server import FastMCP

from .backend_client import BillGuardAPI
from .customer_tool import register_customer_tool
from .invoice_tool import register_invoice_tool
from .payment_tool import register_payment_tool
from .prebill_tool import register_prebill_tool
from .purchase_order_tool import register_purchase_order_tool
from .shipment_tool import register_shipment_tool


def create_server(api: BillGuardAPI | None = None) -> FastMCP:
    """Create the MCP server and register its six tools."""
    backend = api or BillGuardAPI.from_environment()
    server = FastMCP("BillGuard")
    register_invoice_tool(server, backend)
    register_purchase_order_tool(server, backend)
    register_shipment_tool(server, backend)
    register_customer_tool(server, backend)
    register_payment_tool(server, backend)
    register_prebill_tool(server, backend)
    return server


if __name__ == "__main__":
    create_server().run(transport="stdio")
