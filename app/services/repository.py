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
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path or DATABASE_PATH)
        if not self.path.is_absolute():
            self.path = Path.cwd() / self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA)

    def seed_from_files(self, directory: Path) -> None:
        directory = Path(directory)
        customers = self._read_csv(directory / "customers.csv")
        contracts = self._read_csv(directory / "contracts.csv")
        purchase_orders = self._read_csv(directory / "purchase_orders.csv")
        purchase_order_lines = self._read_csv(directory / "purchase_order_lines.csv")
        invoices = self._read_csv(directory / "invoices.csv")
        invoice_lines = self._read_csv(directory / "invoice_line_items.csv")
        shipment_rows = self._read_csv(directory / "shipment_records.csv")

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
                    acceptance_received
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                    ),
                )

            for po_id, rows in shipment_lines_by_po.items():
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
        with path.open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    @staticmethod
    def _as_bool(value: str) -> bool:
        normalized = value.strip().casefold()
        if normalized in {"true", "1", "yes"}:
            return True
        if normalized in {"false", "0", "no"}:
            return False
        raise ValueError(f"Expected a boolean CSV value, received {value!r}.")

    def list_invoices(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        query = """SELECT i.invoice_id,i.customer_id,i.invoice_number,i.invoice_date,i.due_date,
            i.po_number,COALESCE(r.status,'pending') AS status
            FROM invoices i LEFT JOIN invoice_reviews r ON r.invoice_id=i.invoice_id"""
        parameters: tuple[Any, ...]
        if status:
            query += " WHERE COALESCE(r.status,'pending')=?"
            parameters = (status, limit)
        else:
            parameters = (limit,)
        query += " ORDER BY i.invoice_id LIMIT ?"
        with self.connection() as conn:
            rows = conn.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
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
            related = conn.execute(
                "SELECT invoice_id,invoice_number,po_number,lines_json FROM invoices "
                "WHERE invoice_id<>? AND (po_number=? OR (customer_id=? AND invoice_number=?))",
                (
                    invoice_id,
                    record["po_number"],
                    record["customer_id"],
                    record["invoice_number"],
                ),
            ).fetchall()
            duplicate = conn.execute(
                "SELECT 1 FROM invoices WHERE customer_id=? AND invoice_number=? "
                "AND invoice_id<? LIMIT 1",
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
        record["related_invoices"] = [
            {
                "invoice_id": item["invoice_id"],
                "invoice_number": item["invoice_number"],
                "po_number": item["po_number"],
                "lines": json.loads(item["lines_json"]),
            }
            for item in related
        ]
        return record

    def save_prebill(self, invoice_id: str, result: dict[str, Any]) -> None:
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO invoice_reviews(invoice_id,status,prebill_json,updated_at)
                VALUES(?,?,?,?) ON CONFLICT(invoice_id) DO UPDATE SET
                status=excluded.status,prebill_json=excluded.prebill_json,
                updated_at=excluded.updated_at
                WHERE invoice_reviews.status<>'released'""",
                (
                    invoice_id,
                    result["decision"],
                    json.dumps(result, default=str),
                    datetime.now(UTC).isoformat(),
                ),
            )
            self._audit(conn, "agent", "prebill_checked", "invoice", invoice_id, result)

    def approve_invoice(self, invoice_id: str, owner: str, note: str | None) -> None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT status FROM invoice_reviews WHERE invoice_id=?", (invoice_id,)
            ).fetchone()
            if not conn.execute(
                "SELECT 1 FROM invoices WHERE invoice_id=?", (invoice_id,)
            ).fetchone():
                raise KeyError(invoice_id)
            if not row or row["status"] != "passed":
                raise ValueError("Only a passed invoice can be approved for release.")
            conn.execute(
                "UPDATE invoice_reviews SET status='released',updated_at=? WHERE invoice_id=?",
                (datetime.now(UTC).isoformat(), invoice_id),
            )
            self._audit(
                conn, owner, "invoice_release_approved", "invoice", invoice_id, {"note": note}
            )

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY created_at DESC LIMIT ?", (limit,)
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
