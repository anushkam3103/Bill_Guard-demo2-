import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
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
        files = {
            "purchase_orders": "purchase_orders.json",
            "invoices": "train/invoices.json",
            "shipments": "shipments.json",
            "acceptances": "acceptances.json",
        }
        with self.connection() as conn:
            if conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]:
                return
            for row in json.loads(
                (directory / files["purchase_orders"]).read_text(encoding="utf-8")
            ):
                conn.execute(
                    "INSERT INTO purchase_orders VALUES(?,?,?,?,?)",
                    (
                        row["po_number"],
                        row["customer_id"],
                        row["terms"],
                        json.dumps(row["lines"]),
                        int(row["freight_included"]),
                    ),
                )
            for row in json.loads((directory / files["invoices"]).read_text(encoding="utf-8")):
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
                        row["payment_terms"],
                        row["po_number"],
                        json.dumps(row["lines"]),
                        row["freight"],
                        row["stated_total"],
                        row.get("shipment_id"),
                        row.get("acceptance_id"),
                        int(row["acceptance_received"]),
                    ),
                )
            for row in json.loads((directory / files["shipments"]).read_text(encoding="utf-8")):
                conn.execute(
                    "INSERT INTO shipments VALUES(?,?,?)",
                    (row["shipment_id"], row["po_number"], json.dumps(row["lines"])),
                )
            for row in json.loads((directory / files["acceptances"]).read_text(encoding="utf-8")):
                conn.execute(
                    "INSERT INTO acceptances VALUES(?,?,?,?)",
                    (
                        row["acceptance_id"],
                        row["invoice_id"],
                        int(row["signed"]),
                        row.get("document_path"),
                    ),
                )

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
            duplicate = conn.execute(
                "SELECT 1 FROM invoices WHERE customer_id=? AND invoice_number=? "
                "AND invoice_id<? LIMIT 1",
                (record["customer_id"], record["invoice_number"], invoice_id),
            ).fetchone()
        record["po"] = dict(po) if po else None
        if record["po"]:
            record["po"]["lines"] = json.loads(record["po"].pop("lines_json"))
        record["shipment"] = dict(shipment) if shipment else None
        if record["shipment"]:
            record["shipment"]["lines"] = json.loads(record["shipment"].pop("lines_json"))
        record["acceptance"] = dict(acceptance) if acceptance else None
        if record["acceptance"]:
            record["acceptance"]["signed"] = bool(record["acceptance"]["signed"])
        record["labels"] = ["duplicate_invoice"] if duplicate else []
        return record

    def save_prebill(self, invoice_id: str, result: dict[str, Any]) -> None:
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO invoice_reviews(invoice_id,status,prebill_json,updated_at)
                VALUES(?,?,?,?) ON CONFLICT(invoice_id) DO UPDATE SET
                status=excluded.status,prebill_json=excluded.prebill_json,
                updated_at=excluded.updated_at""",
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
