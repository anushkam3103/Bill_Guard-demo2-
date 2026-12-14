# BillGuard MCP server

This MCP server uses the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
and calls the existing FastAPI API. It does not duplicate Pre-Bill logic or
access the database directly. Python 3.12 is the tested runtime.

## Files and tools

- `server.py` starts the MCP server and registers the six tools.
- `backend_client.py` handles HTTP requests, authentication, and API errors.
- Each `*_tool.py` file registers one tool.

| Tool | Input | Existing API route | Structured output |
| --- | --- | --- | --- |
| `get_invoice` | `invoice_id` | `GET /api/v1/invoices/{invoice_id}` | Invoice fields such as `invoice_id`, `customer_id`, `invoice_number`, `po_number`, `lines`, plus related `po`, `shipment`, and `acceptance` data. |
| `get_purchase_order` | `po_number` | `GET /api/v1/purchase-orders/{po_number}` | `po_number`, `customer_id`, `terms`, `lines`, `freight_included`. |
| `get_shipment` | `invoice_id` | Gets the invoice detail and returns its `shipment` field | `{"invoice_id": "...", "shipment": {...}}`; shipment can be `null`. The backend has no separate shipment-by-ID route. |
| `get_customer` | `customer_id` | `GET /api/v1/customers/{customer_id}` | `customer_id`, `customer_name`, `region`, `city`, `country`, `currency`, `historical_avg_days_to_pay`. |
| `get_payment_history` | `invoice_id` | `GET /api/v1/payments` | `{"invoice_id": "...", "payments": [...], "count": n}`; fetches all pages. |
| `validate_invoice` | `invoice_id` | `POST /api/v1/invoices/{invoice_id}/validate` | Existing Pre-Bill result fields including `decision`, `severity`, `explanation`, `variances`, and `confidence`. This writes the normal validation result. |

## Run locally

Install the MCP dependencies into Python 3.12:

```powershell
py -3.12 -m pip install -r .\backend\mcp\requirements.txt
```

Start the integrated FastAPI backend in one PowerShell window. Use the same
local key when starting the MCP server:

```powershell
$env:BILLGUARD_API_KEY = "your-local-key"
py -3.12 -m uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8002
```

In a second window, from the repository root:

```powershell
$env:BILLGUARD_API_URL = "http://127.0.0.1:8002"
$env:BILLGUARD_API_KEY = "your-local-key"
py -3.12 -m backend.mcp.server
```

The MCP server uses stdio, so it waits quietly for an MCP client. For Entra
authentication, set `BILLGUARD_BEARER_TOKEN` instead of `BILLGUARD_API_KEY`.
Do not commit credentials.

## Connect from Google ADK

Install ADK's MCP extra in the same Python environment that has the MCP
requirements:

```powershell
py -3.12 -m pip install "google-adk[mcp]"
```

Set `BILLGUARD_API_URL` and the backend credential before starting ADK. Use
this toolset in your agent:

```python
from pathlib import Path
import sys

from google.adk.agents import LlmAgent
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from mcp import StdioServerParameters

billguard_tools = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable,
            args=["-m", "backend.mcp.server"],
            cwd=str(Path.cwd()),
        )
    )
)

root_agent = LlmAgent(
    name="billguard_agent",
    model="gemini-flash-latest",
    instruction="Use the BillGuard tools to look up records and validate invoices.",
    tools=[billguard_tools],
)
```

Run the ADK agent from the repository root. ADK launches the MCP subprocess and
the subprocess inherits the configured environment variables.

## Tests

Run from the repository root:

```powershell
py -3.12 -m unittest discover -s .\backend\mcp\tests -v
```
