"""Shared HTTP client for the existing BillGuard API."""

from __future__ import annotations

from collections.abc import Awaitable
import os
from typing import Any, TypeVar
from urllib.parse import quote

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

DEFAULT_API_URL = "http://127.0.0.1:8000"
REQUEST_TIMEOUT_SECONDS = 120.0
PAGE_SIZE = 500
READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    open_world_hint=False,
)

_T = TypeVar("_T")


class BackendAPIError(Exception):
    """A safe, user-facing failure while calling the BillGuard API."""


class BillGuardAPI:
    """HTTP access to existing API routes; this class does not access the database."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_API_URL,
        api_key: str | None = None,
        bearer_token: str | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("BILLGUARD_API_URL must use http:// or https://.")
        self.api_key = api_key
        self.bearer_token = bearer_token
        self.timeout = timeout
        self.transport = transport

    @classmethod
    def from_environment(cls) -> BillGuardAPI:
        """Read API connection settings without logging credential values."""
        return cls(
            base_url=os.getenv("BILLGUARD_API_URL", DEFAULT_API_URL),
            api_key=os.getenv("BILLGUARD_API_KEY"),
            bearer_token=os.getenv("BILLGUARD_BEARER_TOKEN"),
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        elif self.api_key:
            headers["X-API-Key"] = self.api_key
        else:
            raise BackendAPIError(
                "Set BILLGUARD_API_KEY or BILLGUARD_BEARER_TOKEN before calling tools."
            )
        return headers

    async def _request_json(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
    ) -> dict[str, Any]:
        try:
            response = await client.request(method, path, params=params)
        except httpx.TimeoutException as error:
            raise BackendAPIError("The BillGuard API request timed out.") from error
        except httpx.RequestError as error:
            raise BackendAPIError(
                "Could not reach the BillGuard API. Check BILLGUARD_API_URL "
                "and confirm the backend is running."
            ) from error

        if not response.is_success:
            message = self._error_message(response)
            raise BackendAPIError(
                f"BillGuard API returned HTTP {response.status_code}: {message}"
            )

        try:
            payload = response.json()
        except ValueError as error:
            raise BackendAPIError("The BillGuard API returned invalid JSON.") from error
        if not isinstance(payload, dict):
            raise BackendAPIError("The BillGuard API returned an unexpected response.")
        return payload

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        if response.status_code >= 500:
            return "The backend could not complete the request."
        try:
            payload = response.json()
        except ValueError:
            return "The request was rejected."
        if not isinstance(payload, dict):
            return "The request was rejected."

        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail
        return "The request was rejected."

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=self._headers(),
            timeout=self.timeout,
            transport=self.transport,
        )

    async def _get(self, path: str) -> dict[str, Any]:
        async with self._client() as client:
            return await self._request_json(client, "GET", path)

    async def get_invoice(self, invoice_id: str) -> dict[str, Any]:
        return await self._get(f"/api/v1/invoices/{quote(invoice_id, safe='')}")

    async def get_purchase_order(self, po_number: str) -> dict[str, Any]:
        return await self._get(
            f"/api/v1/purchase-orders/{quote(po_number, safe='')}"
        )

    async def get_shipment(self, invoice_id: str) -> dict[str, Any]:
        invoice = await self.get_invoice(invoice_id)
        return {
            "invoice_id": invoice_id,
            "shipment": invoice.get("shipment"),
        }

    async def get_customer(self, customer_id: str) -> dict[str, Any]:
        return await self._get(f"/api/v1/customers/{quote(customer_id, safe='')}")

    async def get_payment_history(self, invoice_id: str) -> dict[str, Any]:
        payments: list[dict[str, Any]] = []
        offset = 0
        async with self._client() as client:
            while True:
                page = await self._request_json(
                    client,
                    "GET",
                    "/api/v1/payments",
                    params={
                        "invoice_id": invoice_id,
                        "limit": PAGE_SIZE,
                        "offset": offset,
                    },
                )
                items = page.get("items")
                count = page.get("count")
                if (
                    not isinstance(items, list)
                    or not isinstance(count, int)
                    or count < 0
                    or count != len(items)
                    or any(not isinstance(item, dict) for item in items)
                ):
                    raise BackendAPIError(
                        "The BillGuard API returned an invalid payments page."
                    )
                payments.extend(items)
                if count < PAGE_SIZE:
                    break
                offset += count

        return {"invoice_id": invoice_id, "payments": payments, "count": len(payments)}

    async def validate_invoice(self, invoice_id: str) -> dict[str, Any]:
        async with self._client() as client:
            return await self._request_json(
                client,
                "POST",
                f"/api/v1/invoices/{quote(invoice_id, safe='')}/validate",
            )


async def call_tool(operation: Awaitable[_T]) -> _T:
    """Convert backend request failures into errors the MCP client can display."""
    try:
        return await operation
    except BackendAPIError as error:
        raise ToolError(str(error)) from error
