"""Store and retrieve BillGuard business data in a SQLite database."""

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config import DATABASE_PATH
from app.database.config import (
    DatabaseConfigurationError,
    DatabaseProvider,
    DatabaseSettings,
)
from app.database.connection import DatabaseConnectionFactory

MIGRATIONS_PATH = Path(__file__).resolve().parents[1] / "database" / "migrations"


class InvoiceStateConflictError(ValueError):
    """Raised when an operation conflicts with the invoice's current state."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_orders (
  po_number TEXT PRIMARY KEY, customer_id TEXT NOT NULL, terms TEXT NOT NULL,
  lines_json TEXT NOT NULL, freight_included INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS invoices (
  invoice_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, invoice_number TEXT NOT NULL,
  invoice_date TEXT NOT NULL, due_date TEXT NOT NULL, payment_terms TEXT NOT NULL,
  po_number TEXT NOT NULL, lines_json TEXT NOT NULL, freight TEXT NOT NULL,
  stated_total TEXT NOT NULL, shipment_id TEXT, acceptance_id TEXT,
  acceptance_received INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS shipments (
  shipment_id TEXT PRIMARY KEY, po_number TEXT NOT NULL, lines_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS acceptances (
  acceptance_id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, signed INTEGER NOT NULL,
  document_path TEXT
);
CREATE TABLE IF NOT EXISTS invoice_reviews (
  invoice_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'pending',
  prebill_json TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_events (
  event_id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
  entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, detail_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


class Repository:
    """Provide the database operations used by the backend."""

    def __init__(self, path: Path | str | None = None):
        """Set up the database file and create any missing tables."""
        settings = DatabaseSettings.from_environment()
        if settings.provider is not DatabaseProvider.SQLITE:
            raise DatabaseConfigurationError(
                "SQL Server connections are available, but Repository query support "
                "is not included until the next implementation phase."
            )
        self.database = DatabaseConnectionFactory(settings)
        self.path = Path(path or settings.sqlite_path or DATABASE_PATH)
        if not self.path.is_absolute():
            self.path = Path.cwd() / self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connection(self):
        """Open a database connection and save or undo changes as needed."""
        connection = self.database.connect(sqlite_path=self.path)
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create the tables and apply database updates that have not run yet."""
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for migration_path in sorted(MIGRATIONS_PATH.glob("*.sql")):
                version = int(migration_path.name.split("_", maxsplit=1)[0])
                applied = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version=?", (version,)
                ).fetchone()
                if applied:
                    continue
                # Apply each database update only the first time.
                migration_sql = migration_path.read_text(encoding="utf-8")
                conn.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + migration_sql
                    + "\nINSERT INTO schema_migrations(version, applied_at) "
                    + f"VALUES({version}, strftime('%Y-%m-%dT%H:%M:%fZ','now'));\n"
                    + "COMMIT;"
                )

    def seed_from_files(self, directory: Path) -> None:
        """Load the starter business records from CSV files."""
        directory = Path(directory)
        customers = self._read_csv(directory / "customers.csv")
        contracts = self._read_csv(directory / "contracts.csv")
        purchase_orders = self._read_csv(directory / "purchase_orders.csv")
        purchase_order_lines = self._read_csv(directory / "purchase_order_lines.csv")
        invoices = self._read_csv(directory / "invoices.csv")
        invoice_lines = self._read_csv(directory / "invoice_line_items.csv")
        shipment_rows = self._read_csv(directory / "shipment_records.csv")

        # Build quick lookups so related CSV rows can be connected by their IDs.
        customers_by_id = {row["customer_id"]: row for row in customers}
        contracts_by_id = {row["contract_id"]: row for row in contracts}
        po_lines_by_id: dict[str, dict[str, str]] = {}
        po_lines_by_po: dict[str, list[dict[str, str]]] = {}
        for row in purchase_order_lines:
            po_lines_by_id[row["po_line_id"]] = row
            po_lines_by_po.setdefault(row["po_id"], []).append(row)

        invoice_lines_by_invoice: dict[str, list[dict[str, str]]] = {}
        for row in invoice_lines:
            invoice_lines_by_invoice.setdefault(row["invoice_id"], []).append(row)

        shipment_lines_by_po: dict[str, list[dict[str, str]]] = {}
        for row in shipment_rows:
            shipment_lines_by_po.setdefault(row["po_id"], []).append(row)

        purchase_orders_by_id = {row["po_id"]: row for row in purchase_orders}
        for row in purchase_orders:
            if row["customer_id"] not in customers_by_id:
                raise ValueError(f"Unknown customer {row['customer_id']} for PO {row['po_id']}.")
            if row["contract_id"] not in contracts_by_id:
                raise ValueError(f"Unknown contract {row['contract_id']} for PO {row['po_id']}.")

        invoice_ids_by_acceptance: dict[str, str] = {}
        for row in invoices:
            if row["po_id"] not in purchase_orders_by_id:
                raise ValueError(f"Unknown PO {row['po_id']} for invoice {row['invoice_id']}.")
            if row["customer_id"] not in customers_by_id:
                raise ValueError(
                    f"Unknown customer {row['customer_id']} for invoice {row['invoice_id']}."
                )
            acceptance_id = row["acceptance_certificate_id"].strip()
            if acceptance_id:
                invoice_ids_by_acceptance.setdefault(acceptance_id, row["invoice_id"])

        with self.connection() as conn:
            for customer in customers:
                conn.execute(
                    """INSERT OR IGNORE INTO customers(
                    customer_id,customer_name,region,city,country,currency,
                    historical_avg_days_to_pay
                    ) VALUES(?,?,?,?,?,?,?)""",
                    (
                        customer["customer_id"],
                        customer["customer_name"],
                        customer["region"],
                        customer["city"],
                        customer["country"],
                        customer["currency"],
                        int(customer["historical_avg_days_to_pay"]),
                    ),
                )
            for invoice in invoices:
                conn.execute(
                    "UPDATE invoices SET currency=? WHERE invoice_id=? AND currency=''",
                    (invoice["currency"], invoice["invoice_id"]),
                )
            # Load the sample invoices only once, but keep customer and currency data current.
            if conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]:
                return

            for po in purchase_orders:
                contract = contracts_by_id[po["contract_id"]]
                lines = [
                    {
                        "po_line_id": line["po_line_id"],
                        "description": line["product_name"],
                        "quantity": line["quantity"],
                        "unit": line["uom"],
                        "unit_price": line["unit_price"],
                        "tax_rate": line["tax_rate"],
                    }
                    for line in po_lines_by_po.get(po["po_id"], [])
                ]
                conn.execute(
                    "INSERT INTO purchase_orders VALUES(?,?,?,?,?)",
                    (
                        po["po_id"],
                        po["customer_id"],
                        f"{contract['payment_terms_days']} days",
                        json.dumps(lines),
                        int(self._as_bool(contract["freight_included_in_price"])),
                    ),
                )

            acceptance_records: dict[str, tuple[str, int, str | None]] = {}
            for po in purchase_orders:
                acceptance_id = po["acceptance_certificate_id"].strip()
                if not acceptance_id:
                    continue
                relative_path = po["acceptance_certificate_path"].strip()
                document_path = directory / relative_path if relative_path else None
                exists = bool(document_path and document_path.is_file())
                acceptance_records[acceptance_id] = (
                    invoice_ids_by_acceptance.get(acceptance_id, ""),
                    int(exists),
                    relative_path or None,
                )

            for row in invoices:
                po = purchase_orders_by_id[row["po_id"]]
                acceptance_id = row["acceptance_certificate_id"].strip()
                certificate_path = po["acceptance_certificate_path"].strip()
                certificate_exists = bool(
                    acceptance_id
                    and certificate_path
                    and (directory / certificate_path).is_file()
                )
                lines = []
                for line in invoice_lines_by_invoice.get(row["invoice_id"], []):
                    po_line = po_lines_by_id.get(line["po_line_id"])
                    if po_line is None:
                        raise ValueError(
                            f"Unknown PO line {line['po_line_id']} for invoice "
                            f"{row['invoice_id']}."
                        )
                    lines.append(
                        {
                            "po_line_id": line["po_line_id"],
                            "description": line["product_name"],
                            "quantity": line["quantity"],
                            "unit": line["uom"],
                            "unit_price": line["unit_price"],
                            "amount": line["line_total"],
                            "tax_rate": line["tax_rate"],
                            "tax_amount": line["tax_amount"],
                        }
                    )

                shipment_id = (
                    f"SHIP-{row['po_id']}" if shipment_lines_by_po.get(row["po_id"]) else None
                )
                conn.execute(
                    """INSERT INTO invoices(
                    invoice_id,customer_id,invoice_number,invoice_date,due_date,payment_terms,
                    po_number,lines_json,freight,stated_total,shipment_id,acceptance_id,
                    acceptance_received,currency
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row["invoice_id"],
                        row["customer_id"],
                        row["invoice_number"],
                        row["invoice_date"],
                        row["due_date"],
                        f"{row['payment_terms_days']} days",
                        row["po_id"],
                        json.dumps(lines),
                        row["freight_amount"],
                        row["total_amount"],
                        shipment_id,
                        acceptance_id or None,
                        int(certificate_exists),
                        row["currency"],
                    ),
                )

            for po_id, rows in shipment_lines_by_po.items():
                # Add together separate shipments for the same purchase order line.
                lines_by_po_line: dict[str, Decimal] = {}
                for row in rows:
                    lines_by_po_line[row["po_line_id"]] = (
                        lines_by_po_line.get(row["po_line_id"], Decimal(0))
                        + Decimal(row["shipped_quantity"])
                    )
                conn.execute(
                    "INSERT INTO shipments VALUES(?,?,?)",
                    (
                        f"SHIP-{po_id}",
                        po_id,
                        json.dumps(
                            [
                                {"po_line_id": line_id, "quantity": str(quantity)}
                                for line_id, quantity in lines_by_po_line.items()
                            ]
                        ),
                    ),
                )

            for acceptance_id, record in acceptance_records.items():
                conn.execute(
                    "INSERT INTO acceptances VALUES(?,?,?,?)",
                    (acceptance_id, *record),
                )

    @staticmethod
    def _read_csv(path: Path) -> list[dict[str, str]]:
        """Read a CSV file and return its rows as dictionaries."""
        with path.open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    @staticmethod
    def _as_bool(value: str) -> bool:
        """Convert common true/false words from the CSV files into a boolean."""
        normalized = value.strip().casefold()
        if normalized in {"true", "1", "yes"}:
            return True
        if normalized in {"false", "0", "no"}:
            return False
        raise ValueError(f"Expected a boolean CSV value, received {value!r}.")

    # Customer methods create, update, and look up customer records.
    def list_customers(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM customers ORDER BY customer_id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_customer(self, customer_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM customers WHERE customer_id=?", (customer_id,)
            ).fetchone()
        return dict(row) if row else None

    def create_customer(
        self, customer: dict[str, Any], *, actor: str = "api-key"
    ) -> dict[str, Any]:
        with self.connection() as conn:
            try:
                conn.execute(
                    """INSERT INTO customers(
                    customer_id,customer_name,region,city,country,currency,
                    historical_avg_days_to_pay
                    ) VALUES(?,?,?,?,?,?,?)""",
                    (
                        customer["customer_id"],
                        customer["customer_name"],
                        customer["region"],
                        customer["city"],
                        customer["country"],
                        customer["currency"],
                        customer["historical_avg_days_to_pay"],
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError(
                    f"Customer already exists: {customer['customer_id']}"
                ) from error
            self._audit(
                conn,
                actor,
                "customer_created",
                "customer",
                customer["customer_id"],
                customer,
            )
        return self.get_customer(customer["customer_id"]) or customer

    def update_customer(
        self, customer_id: str, customer: dict[str, Any], *, actor: str = "api-key"
    ) -> dict[str, Any]:
        with self.connection() as conn:
            cursor = conn.execute(
                """UPDATE customers SET customer_name=?,region=?,city=?,country=?,
                currency=?,historical_avg_days_to_pay=? WHERE customer_id=?""",
                (
                    customer["customer_name"],
                    customer["region"],
                    customer["city"],
                    customer["country"],
                    customer["currency"],
                    customer["historical_avg_days_to_pay"],
                    customer_id,
                ),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Customer not found: {customer_id}")
            self._audit(
                conn,
                actor,
                "customer_updated",
                "customer",
                customer_id,
                customer,
            )
        return self.get_customer(customer_id) or {"customer_id": customer_id}

    # Purchase order methods keep each order linked to its customer.
    def list_purchase_orders(
        self, customer_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM purchase_orders"
        parameters: tuple[Any, ...]
        if customer_id:
            query += " WHERE customer_id=?"
            parameters = (customer_id, limit, offset)
        else:
            parameters = (limit, offset)
        query += " ORDER BY po_number LIMIT ? OFFSET ?"
        with self.connection() as conn:
            rows = conn.execute(query, parameters).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["lines"] = json.loads(result.pop("lines_json"))
            result["freight_included"] = bool(result["freight_included"])
            results.append(result)
        return results

    def get_purchase_order(self, po_number: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM purchase_orders WHERE po_number=?", (po_number,)
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["lines"] = json.loads(result.pop("lines_json"))
        result["freight_included"] = bool(result["freight_included"])
        return result

    def create_purchase_order(
        self, purchase_order: dict[str, Any], *, actor: str = "api-key"
    ) -> dict[str, Any]:
        with self.connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM customers WHERE customer_id=?",
                (purchase_order["customer_id"],),
            ).fetchone():
                raise KeyError(f"Customer not found: {purchase_order['customer_id']}")
            try:
                conn.execute(
                    "INSERT INTO purchase_orders VALUES(?,?,?,?,?)",
                    (
                        purchase_order["po_number"],
                        purchase_order["customer_id"],
                        purchase_order["terms"],
                        json.dumps(purchase_order["lines"], default=str),
                        int(purchase_order["freight_included"]),
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError(
                    f"Purchase order already exists: {purchase_order['po_number']}"
                ) from error
            self._audit(
                conn,
                actor,
                "purchase_order_created",
                "purchase_order",
                purchase_order["po_number"],
                purchase_order,
            )
        return (
            self.get_purchase_order(purchase_order["po_number"])
            or {"po_number": purchase_order["po_number"]}
        )

    def update_purchase_order(
        self,
        po_number: str,
        purchase_order: dict[str, Any],
        *,
        actor: str = "api-key",
    ) -> dict[str, Any]:
        with self.connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM purchase_orders WHERE po_number=?", (po_number,)
            ).fetchone():
                raise KeyError(f"Purchase order not found: {po_number}")
            if conn.execute(
                "SELECT 1 FROM invoices WHERE po_number=? LIMIT 1", (po_number,)
            ).fetchone():
                raise ValueError(
                    "Purchase orders linked to invoices cannot be changed through this API."
                )
            if not conn.execute(
                "SELECT 1 FROM customers WHERE customer_id=?",
                (purchase_order["customer_id"],),
            ).fetchone():
                raise KeyError(f"Customer not found: {purchase_order['customer_id']}")
            conn.execute(
                """UPDATE purchase_orders SET customer_id=?,terms=?,lines_json=?,
                freight_included=? WHERE po_number=?""",
                (
                    purchase_order["customer_id"],
                    purchase_order["terms"],
                    json.dumps(purchase_order["lines"], default=str),
                    int(purchase_order["freight_included"]),
                    po_number,
                ),
            )
            self._audit(
                conn,
                actor,
                "purchase_order_updated",
                "purchase_order",
                po_number,
                purchase_order,
            )
        return self.get_purchase_order(po_number) or {"po_number": po_number}

    # Invoice methods store invoice details and connect them to related records.
    def list_invoices(
        self, status: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        query = """SELECT i.invoice_id,i.customer_id,i.invoice_number,i.invoice_date,i.due_date,
            i.currency,i.po_number,COALESCE(r.status,'pending') AS status
            FROM invoices i LEFT JOIN invoice_reviews r ON r.invoice_id=i.invoice_id"""
        parameters: tuple[Any, ...]
        if status:
            query += " WHERE COALESCE(r.status,'pending')=?"
            parameters = (status, limit, offset)
        else:
            parameters = (limit, offset)
        query += " ORDER BY i.invoice_id LIMIT ? OFFSET ?"
        with self.connection() as conn:
            rows = conn.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def create_invoice(
        self, invoice: dict[str, Any], *, actor: str = "api-key"
    ) -> dict[str, Any]:
        with self.connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM customers WHERE customer_id=?", (invoice["customer_id"],)
            ).fetchone():
                raise KeyError(f"Customer not found: {invoice['customer_id']}")
            po = conn.execute(
                "SELECT customer_id FROM purchase_orders WHERE po_number=?",
                (invoice["po_number"],),
            ).fetchone()
            if not po:
                raise KeyError(f"Purchase order not found: {invoice['po_number']}")
            if po["customer_id"] != invoice["customer_id"]:
                raise ValueError("Invoice customer must match the purchase order customer.")
            try:
                conn.execute(
                    """INSERT INTO invoices(
                    invoice_id,customer_id,invoice_number,invoice_date,due_date,payment_terms,
                    po_number,lines_json,freight,stated_total,shipment_id,acceptance_id,
                    acceptance_received,currency
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        invoice["invoice_id"],
                        invoice["customer_id"],
                        invoice["invoice_number"],
                        str(invoice["invoice_date"]),
                        str(invoice["due_date"]),
                        invoice["payment_terms"],
                        invoice["po_number"],
                        json.dumps(invoice["lines"], default=str),
                        str(invoice["freight"]),
                        str(invoice["stated_total"]),
                        invoice.get("shipment_id"),
                        invoice.get("acceptance_id"),
                        int(invoice["acceptance_received"]),
                        invoice["currency"],
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError(f"Invoice already exists: {invoice['invoice_id']}") from error
            self._audit(
                conn, actor, "invoice_created", "invoice", invoice["invoice_id"], invoice
            )
        return self.get_invoice(invoice["invoice_id"]) or {"invoice_id": invoice["invoice_id"]}

    def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        """Return an invoice together with its order, shipment, and approval details."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM invoices WHERE invoice_id=?", (invoice_id,)
            ).fetchone()
            if not row:
                return None
            record = dict(row)
            record["lines"] = json.loads(record.pop("lines_json"))
            record["acceptance_received"] = bool(record["acceptance_received"])
            po = conn.execute(
                "SELECT * FROM purchase_orders WHERE po_number=?", (record["po_number"],)
            ).fetchone()
            shipment = conn.execute(
                "SELECT * FROM shipments WHERE shipment_id=?", (record["shipment_id"],)
            ).fetchone()
            acceptance = conn.execute(
                "SELECT * FROM acceptances WHERE acceptance_id=?", (record["acceptance_id"],)
            ).fetchone()
            invoices_for_po = conn.execute(
                "SELECT lines_json FROM invoices WHERE po_number=?", (record["po_number"],)
            ).fetchall()
            duplicate = conn.execute(
                "SELECT 1 FROM invoices WHERE customer_id=? AND invoice_number=? "
                "AND invoice_id<>? LIMIT 1",
                (record["customer_id"], record["invoice_number"], invoice_id),
            ).fetchone()
        record["po"] = dict(po) if po else None
        if record["po"]:
            record["po"]["lines"] = json.loads(record["po"].pop("lines_json"))
            total_invoiced_by_line: dict[str, Decimal] = {}
            for invoice_row in invoices_for_po:
                for line in json.loads(invoice_row["lines_json"]):
                    po_line_id = line.get("po_line_id")
                    if po_line_id:
                        # Count invoices split across the same purchase order line.
                        total_invoiced_by_line[po_line_id] = (
                            total_invoiced_by_line.get(po_line_id, Decimal(0))
                            + Decimal(line["quantity"])
                        )
            for line in record["po"]["lines"]:
                line["total_invoiced_quantity"] = str(
                    total_invoiced_by_line.get(line["po_line_id"], Decimal(0))
                )
        record["shipment"] = dict(shipment) if shipment else None
        if record["shipment"]:
            record["shipment"]["lines"] = json.loads(record["shipment"].pop("lines_json"))
        record["acceptance"] = dict(acceptance) if acceptance else None
        if record["acceptance"]:
            record["acceptance"]["signed"] = bool(record["acceptance"]["signed"])
        record["labels"] = ["duplicate_invoice"] if duplicate else []
        return record

    def save_prebill(self, invoice_id: str, result: dict[str, Any]) -> None:
        """Save the latest invoice check and add it to the validation history."""
        with self.connection() as conn:
            now = datetime.now(UTC).isoformat()
            cursor = conn.execute(
                """INSERT INTO invoice_reviews(invoice_id,status,prebill_json,updated_at)
                VALUES(?,?,?,?) ON CONFLICT(invoice_id) DO UPDATE SET
                status=excluded.status,prebill_json=excluded.prebill_json,
                updated_at=excluded.updated_at
                WHERE invoice_reviews.status <> 'released'""",
                (
                    invoice_id,
                    result["decision"],
                    json.dumps(result, default=str),
                    now,
                ),
            )
            if cursor.rowcount == 0:
                raise InvoiceStateConflictError(
                    "Released invoices cannot be revalidated."
                )
            conn.execute(
                """INSERT INTO validation_results(
                validation_id,invoice_id,decision,result_json,created_at
                ) VALUES(?,?,?,?,?)""",
                (str(uuid4()), invoice_id, result["decision"], json.dumps(result, default=str), now),
            )
            self._audit(conn, "agent", "prebill_checked", "invoice", invoice_id, result)

    def get_latest_validation(self, invoice_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                """SELECT * FROM validation_results WHERE invoice_id=?
                ORDER BY created_at DESC LIMIT 1""",
                (invoice_id,),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["result"] = json.loads(result.pop("result_json"))
        return result

    def get_invoice_review_status(self, invoice_id: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT status FROM invoice_reviews WHERE invoice_id=?",
                (invoice_id,),
            ).fetchone()
        return row["status"] if row else None

    # Payment methods record and retrieve payments attached to invoices.
    def list_payments(
        self, invoice_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM payments"
        parameters: tuple[Any, ...]
        if invoice_id:
            query += " WHERE invoice_id=?"
            parameters = (invoice_id, limit, offset)
        else:
            parameters = (limit, offset)
        query += " ORDER BY created_at DESC,payment_id LIMIT ? OFFSET ?"
        with self.connection() as conn:
            rows = conn.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def get_payment(self, payment_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM payments WHERE payment_id=?", (payment_id,)
            ).fetchone()
        return dict(row) if row else None

    def create_payment(
        self, payment: dict[str, Any], *, actor: str = "api-key"
    ) -> dict[str, Any]:
        payment_id = payment.get("payment_id") or str(uuid4())
        now = datetime.now(UTC).isoformat()
        with self.connection() as conn:
            invoice = conn.execute(
                "SELECT currency FROM invoices WHERE invoice_id=?",
                (payment["invoice_id"],),
            ).fetchone()
            if not invoice:
                raise KeyError(f"Invoice not found: {payment['invoice_id']}")
            if invoice["currency"] != payment["currency"].upper():
                raise ValueError("Payment currency must match the invoice currency.")
            try:
                conn.execute(
                    """INSERT INTO payments(
                    payment_id,invoice_id,amount,currency,paid_at,method,reference,status,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        payment_id,
                        payment["invoice_id"],
                        str(payment["amount"]),
                        payment["currency"].upper(),
                        str(payment["paid_at"]),
                        payment.get("method"),
                        payment.get("reference"),
                        payment["status"],
                        now,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError(f"Payment already exists: {payment_id}") from error
            self._audit(conn, actor, "payment_recorded", "payment", payment_id, payment)
        return self.get_payment(payment_id) or {"payment_id": payment_id}

    # Collection methods track follow-up work for unpaid invoices.
    def list_collection_activities(
        self, invoice_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM collection_activities"
        parameters: tuple[Any, ...]
        if invoice_id:
            query += " WHERE invoice_id=?"
            parameters = (invoice_id, limit, offset)
        else:
            parameters = (limit, offset)
        query += " ORDER BY created_at DESC,activity_id LIMIT ? OFFSET ?"
        with self.connection() as conn:
            rows = conn.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def get_collection_activity(self, activity_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM collection_activities WHERE activity_id=?", (activity_id,)
            ).fetchone()
        return dict(row) if row else None

    def update_collection_activity(
        self,
        activity_id: str,
        changes: dict[str, Any],
        *,
        actor: str = "api-key",
    ) -> dict[str, Any]:
        """Update allowed follow-up fields and record the change in the audit log."""
        allowed_columns = {"status", "scheduled_at", "outcome", "notes"}
        if not changes or not set(changes).issubset(allowed_columns):
            raise ValueError("Provide at least one valid collection activity field.")
        values = {
            key: str(value) if key == "scheduled_at" and value is not None else value
            for key, value in changes.items()
        }
        assignments = ", ".join(f"{key}=?" for key in values)
        with self.connection() as conn:
            cursor = conn.execute(
                f"UPDATE collection_activities SET {assignments} WHERE activity_id=?",
                (*values.values(), activity_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Collection activity not found: {activity_id}")
            self._audit(
                conn,
                actor,
                "collection_activity_updated",
                "collection_activity",
                activity_id,
                values,
            )
        return self.get_collection_activity(activity_id) or {"activity_id": activity_id}

    def create_collection_activity(
        self, activity: dict[str, Any], *, actor: str = "api-key"
    ) -> dict[str, Any]:
        activity_id = str(uuid4())
        now = datetime.now(UTC).isoformat()
        with self.connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM invoices WHERE invoice_id=?", (activity["invoice_id"],)
            ).fetchone():
                raise KeyError(f"Invoice not found: {activity['invoice_id']}")
            conn.execute(
                """INSERT INTO collection_activities(
                activity_id,invoice_id,activity_type,status,scheduled_at,outcome,notes,
                created_by,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    activity_id,
                    activity["invoice_id"],
                    activity["activity_type"],
                    activity["status"],
                    str(activity["scheduled_at"]) if activity.get("scheduled_at") else None,
                    activity.get("outcome"),
                    activity.get("notes"),
                    actor,
                    now,
                ),
            )
            self._audit(
                conn,
                actor,
                "collection_activity_created",
                "collection_activity",
                activity_id,
                activity,
            )
        return self.get_collection_activity(activity_id) or {"activity_id": activity_id}

    # Approval methods record who approved an invoice for release.
    def list_approvals(
        self, invoice_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM approvals"
        parameters: tuple[Any, ...]
        if invoice_id:
            query += " WHERE invoice_id=?"
            parameters = (invoice_id, limit, offset)
        else:
            parameters = (limit, offset)
        query += " ORDER BY created_at DESC,approval_id LIMIT ? OFFSET ?"
        with self.connection() as conn:
            rows = conn.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def approve_invoice(
        self,
        invoice_id: str,
        owner: str,
        note: str | None,
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Release an invoice only after its review has passed."""
        approval_id = str(uuid4())
        now = datetime.now(UTC).isoformat()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute(
                "SELECT 1 FROM invoices WHERE invoice_id=?", (invoice_id,)
            ).fetchone():
                raise KeyError(invoice_id)
            if conn.execute(
                "SELECT 1 FROM approvals WHERE invoice_id=? LIMIT 1",
                (invoice_id,),
            ).fetchone():
                raise ValueError("Invoice has already been approved for release.")
            cursor = conn.execute(
                """UPDATE invoice_reviews SET status='released',updated_at=?
                WHERE invoice_id=? AND status='passed'""",
                (now, invoice_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Only a passed invoice can be approved for release.")
            conn.execute(
                "INSERT INTO approvals VALUES(?,?,?,?,?)",
                (approval_id, invoice_id, owner, note, now),
            )
            self._audit(
                conn,
                actor or owner,
                "invoice_release_approved",
                "invoice",
                invoice_id,
                {"note": note},
            )
        return {
            "approval_id": approval_id,
            "invoice_id": invoice_id,
            "owner_email": owner,
            "note": note,
            "created_at": now,
        }

    def list_audit(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        """Return recent records of changes made to business data."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        results = [dict(row) for row in rows]
        for row in results:
            row["detail"] = json.loads(row.pop("detail_json"))
        return results

    @staticmethod
    def _audit(
        conn: sqlite3.Connection,
        actor: str,
        action: str,
        entity_type: str,
        entity_id: str,
        detail: dict[str, Any],
    ) -> None:
        conn.execute(
            "INSERT INTO audit_events VALUES(?,?,?,?,?,?,?)",
            (
                str(uuid4()),
                actor,
                action,
                entity_type,
                entity_id,
                json.dumps(detail, default=str),
                datetime.now(UTC).isoformat(),
            ),
        )
