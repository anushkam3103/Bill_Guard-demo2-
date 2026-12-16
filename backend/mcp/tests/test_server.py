from __future__ import annotations

from datetime import timedelta

import unittest
from pathlib import Path
import sys
from collections.abc import Callable

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.server import FastMCP

from backend.mcp.backend_client import BillGuardAPI
from backend.mcp.server import create_server


class BillGuardMCPTests(unittest.IsolatedAsyncioTestCase):
    def _server(
        self, handler: Callable[[httpx.Request], httpx.Response]
    ) -> FastMCP:
        return create_server(
            BillGuardAPI(
                base_url="http://billguard.test",
                api_key="test-key",
                transport=httpx.MockTransport(handler),
            )
        )

    async def test_stdio_server_starts_and_lists_six_tools(self) -> None:
        project_root = Path(__file__).resolve().parents[3]
        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "backend.mcp.server"],
            cwd=project_root,
        )

        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(
                read_stream, write_stream, read_timeout_seconds=timedelta(seconds=10)
            ) as client:
                await client.initialize()
                result = await client.list_tools()

        self.assertEqual(
            {tool.name for tool in result.tools},
            {
                "get_invoice",
                "get_purchase_order",
                "get_shipment",
                "get_customer",
                "get_payment_history",
                "validate_invoice",
            },
        )

    async def test_invoice_tool_returns_backend_json(self) -> None:
        payload = {
            "invoice_id": "INV-1",
            "customer_id": "C-1",
            "invoice_number": "1001",
            "po_number": "PO-1",
            "lines": [],
            "shipment": None,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/api/v1/invoices/INV-1")
            self.assertEqual(request.headers["X-API-Key"], "test-key")
            return httpx.Response(200, json=payload)

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool("get_invoice", {"invoice_id": "INV-1"})

        self.assertFalse(result.isError)
        self.assertEqual(result.structuredContent, payload)

    async def test_purchase_order_tool_uses_po_number(self) -> None:
        payload = {
            "po_number": "PO-1",
            "customer_id": "C-1",
            "terms": "Net 30",
            "lines": [{"po_line_id": "POL-1", "quantity": "2"}],
            "freight_included": False,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/v1/purchase-orders/PO-1")
            return httpx.Response(200, json=payload)

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool(
                "get_purchase_order", {"po_number": "PO-1"}
            )

        self.assertEqual(result.structuredContent, payload)

    async def test_shipment_tool_reads_shipment_from_invoice_details(self) -> None:
        shipment = {
            "shipment_id": "SHIP-1",
            "lines": [{"po_line_id": "POL-1", "quantity": "2"}],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/v1/invoices/INV-1")
            return httpx.Response(
                200,
                json={"invoice_id": "INV-1", "shipment": shipment},
            )

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool("get_shipment", {"invoice_id": "INV-1"})

        self.assertEqual(
            result.structuredContent,
            {"invoice_id": "INV-1", "shipment": shipment},
        )

    async def test_customer_tool_returns_customer_fields(self) -> None:
        payload = {
            "customer_id": "C-1",
            "customer_name": "Example Customer",
            "region": "West",
            "city": "Example City",
            "country": "US",
            "currency": "USD",
            "historical_avg_days_to_pay": 30,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/v1/customers/C-1")
            return httpx.Response(200, json=payload)

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool("get_customer", {"customer_id": "C-1"})

        self.assertEqual(result.structuredContent, payload)

    async def test_payment_history_follows_all_api_pages(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.params["invoice_id"], "INV-1")
            offset = int(request.url.params["offset"])
            if offset == 0:
                items = [{"payment_id": f"PAY-{index}"} for index in range(500)]
            else:
                items = [{"payment_id": "PAY-LAST"}]
            return httpx.Response(
                200,
                json={
                    "items": items,
                    "limit": 500,
                    "offset": offset,
                    "count": len(items),
                },
            )

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool(
                "get_payment_history", {"invoice_id": "INV-1"}
            )

        self.assertFalse(result.isError)
        self.assertEqual(result.structuredContent["count"], 501)
        self.assertEqual(
            result.structuredContent["payments"][-1]["payment_id"], "PAY-LAST"
        )

    async def test_prebill_tool_calls_existing_validate_route(self) -> None:
        payload = {
            "invoice_id": "INV-1",
            "decision": "passed",
            "severity": "none",
            "explanation": "Invoice matches the available evidence.",
            "variances": [],
            "draft_fix": "",
            "calculated_total": "100.00",
            "calculation_working": "100.00",
            "confidence": 1.0,
            "independently_verified": True,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/api/v1/invoices/INV-1/validate")
            return httpx.Response(200, json=payload)

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool("validate_invoice", {"invoice_id": "INV-1"})

        self.assertFalse(result.isError)
        self.assertEqual(result.structuredContent, payload)

    async def test_backend_errors_are_reported_to_the_mcp_client(self) -> None:
        def handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                404,
                json={"detail": "Invoice not found."},
            )

        async with create_connected_server_and_client_session(self._server(handler)) as client:
            result = await client.call_tool("get_invoice", {"invoice_id": "MISSING"})

        self.assertTrue(result.isError)
        self.assertIn("HTTP 404", result.content[0].text)
        self.assertIn("Invoice not found.", result.content[0].text)

    async def test_missing_auth_is_reported_without_requesting_backend(self) -> None:
        server = create_server(BillGuardAPI())

        async with create_connected_server_and_client_session(server) as client:
            result = await client.call_tool("get_customer", {"customer_id": "C-1"})

        self.assertTrue(result.isError)
        self.assertIn("BILLGUARD_API_KEY", result.content[0].text)


if __name__ == "__main__":
    unittest.main()
