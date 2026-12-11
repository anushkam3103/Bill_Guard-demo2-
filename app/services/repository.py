import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config import get_settings

SCHEMA = """
-- SQLite is also serving as the local MVP data store, so these are the main tables I keep.
CREATE TABLE IF NOT EXISTS customers (
  customer_id TEXT PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL,
  payment_history TEXT NOT NULL, state_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS purchase_orders (
  po_number TEXT PRIMARY KEY, customer_id TEXT NOT NULL, terms TEXT NOT NULL,
  lines_json TEXT NOT NULL, freight_included INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS invoices (
  invoice_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, invoice_number TEXT NOT NULL,
  invoice_date TEXT NOT NULL, due_date TEXT NOT NULL, payment_terms TEXT NOT NULL,
  po_number TEXT NOT NULL,
  lines_json TEXT NOT NULL, freight TEXT NOT NULL, stated_total TEXT NOT NULL,
  shipment_id TEXT, acceptance_id TEXT, acceptance_received INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice_reviews (
  invoice_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'pending',
  prebill_json TEXT, updated_at TEXT NOT NULL,
  FOREIGN KEY(invoice_id) REFERENCES invoices(invoice_id)
);
CREATE TABLE IF NOT EXISTS correction_drafts (
  draft_id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, version INTEGER NOT NULL,
  status TEXT NOT NULL, original_json TEXT NOT NULL, proposed_json TEXT NOT NULL,
  validation_json TEXT, created_by TEXT NOT NULL, reviewed_by TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(invoice_id, version)
);
CREATE TABLE IF NOT EXISTS correction_draft_comments (
  comment_id TEXT PRIMARY KEY, draft_id TEXT NOT NULL, invoice_id TEXT NOT NULL,
  reviewer_email TEXT NOT NULL, comment TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviewer_evidence (
  document_id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, document_type TEXT NOT NULL,
  original_filename TEXT NOT NULL, storage_path TEXT NOT NULL, size_bytes INTEGER NOT NULL,
  content_sha256 TEXT NOT NULL, reviewer_email TEXT NOT NULL, attestation_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shipments (
  shipment_id TEXT PRIMARY KEY, po_number TEXT NOT NULL, lines_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS acceptances (
  acceptance_id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, signed INTEGER NOT NULL,
  document_path TEXT
);
CREATE TABLE IF NOT EXISTS collection_drafts (
  draft_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, invoice_id TEXT NOT NULL,
  action TEXT NOT NULL, risk_score REAL NOT NULL, days_overdue INTEGER NOT NULL,
  ageing_bucket TEXT NOT NULL, dso_days INTEGER NOT NULL, message TEXT NOT NULL,
  risk_rationale TEXT NOT NULL DEFAULT '', calculation_working TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending_approval', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replies (
  reply_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, invoice_id TEXT NOT NULL,
  text TEXT NOT NULL, received_at TEXT NOT NULL, classification TEXT, processed_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_events (
  event_id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
  entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, detail_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


# I keep all SQLite reads and writes in one place so the rest of the app stays focused.
class Repository:
    # I set up this adapter or service and check its required configuration.
    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or get_settings().database_url
        # I check this condition before deciding what to do next.
        if not self.database_url.startswith("sqlite:///"):
            raise ValueError("This MVP repository currently supports SQLite only.")
        self.path = Path(self.database_url.removeprefix("sqlite:///"))
        # I check this condition before deciding what to do next.
        if not self.path.is_absolute():
            self.path = Path.cwd() / self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    
    @contextmanager
    # open a database connection, commit successful work, and roll back when something goes wrong.
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        # try this operation and handle a failure if it happens.
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    # create the tables and make small compatibility fixes if the schema is older.
    def initialize(self) -> None:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(collection_drafts)")
            }
            # check this condition before deciding what to do next.
            if "risk_rationale" not in columns:
                conn.execute(
                    "ALTER TABLE collection_drafts ADD COLUMN "
                    "risk_rationale TEXT NOT NULL DEFAULT ''"
                )
            # check this condition before deciding what to do next.
            if "calculation_working" not in columns:
                conn.execute(
                    "ALTER TABLE collection_drafts ADD COLUMN "
                    "calculation_working TEXT NOT NULL DEFAULT ''"
                )

    # load the synthetic JSON files into SQLite only when the database is still empty.
    def seed_from_files(self, directory: Path) -> None:
        files = {
            "customers": "customers.json",
            "purchase_orders": "purchase_orders.json",
            "invoices": "train/invoices.json",
            "shipments": "shipments.json",
            "acceptances": "acceptances.json",
            "replies": "train/replies.json",
        }
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            existing = conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
            # check this condition before deciding what to do next.
            if existing:
                return
            customers = json.loads((directory / files["customers"]).read_text(encoding="utf-8"))
            # go through each item one at a time.
            for row in customers:
                conn.execute(
                    "INSERT INTO customers(customer_id, name, region, payment_history) "
                    "VALUES(?,?,?,?)",
                    (
                        row["customer_id"],
                        row["name"],
                        row["region"],
                        json.dumps(row["payment_history"]),
                    ),
                )
            #go through each item one at a time.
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
            # go through each item one at a time.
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
            #  go through each item one at a time.
            for row in json.loads((directory / files["shipments"]).read_text(encoding="utf-8")):
                conn.execute(
                    "INSERT INTO shipments VALUES(?,?,?)",
                    (row["shipment_id"], row["po_number"], json.dumps(row["lines"])),
                )
            #  go through each item one at a time.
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
            #  go through each item one at a time.
            for row in json.loads((directory / files["replies"]).read_text(encoding="utf-8")):
                conn.execute(
                    "INSERT INTO replies(reply_id,customer_id,invoice_id,text,received_at) "
                    "VALUES(?,?,?,?,?)",
                    (
                        row["reply_id"],
                        row["customer_id"],
                        row["invoice_id"],
                        row["text"],
                        row["received_at"],
                    ),
                )

    # fetch invoices and join in their review status without losing the invoice details.
    def list_invoices(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            # check this condition before deciding what to do next.
            if status:
                rows = conn.execute(
                    """SELECT i.*, COALESCE(r.status,'pending') AS review_status,
                    r.prebill_json AS review_prebill_json
                    FROM invoices i LEFT JOIN invoice_reviews r ON r.invoice_id=i.invoice_id
                    WHERE COALESCE(r.status,'pending')=? ORDER BY i.invoice_id LIMIT ?""",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT i.*, COALESCE(r.status,'pending') AS review_status,
                    r.prebill_json AS review_prebill_json
                    FROM invoices i LEFT JOIN invoice_reviews r ON r.invoice_id=i.invoice_id
                    ORDER BY i.invoice_id LIMIT ?""",
                    (limit,),
                ).fetchall()
        invoices = []
        for row in rows:
            invoice = self._invoice_dict(row)
            invoice["status"] = row["review_status"]
            invoice["prebill_json"] = row["review_prebill_json"]
            invoice.pop("review_status")
            invoice.pop("review_prebill_json")
            invoices.append(invoice)
        return invoices

    # assemble one invoice together with its PO, customer, shipment, acceptance, and duplicate check.
    def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            row = conn.execute(
                "SELECT invoice_id,customer_id,invoice_number,invoice_date,due_date,payment_terms,"
                "po_number,lines_json,freight,stated_total,shipment_id,acceptance_id,"
                "acceptance_received FROM invoices WHERE invoice_id=?",
                (invoice_id,),
            ).fetchone()
            # check this condition before deciding what to do next.
            if not row:
                return None
            result = self._invoice_dict(row)
            po = conn.execute(
                "SELECT * FROM purchase_orders WHERE po_number=?", (row["po_number"],)
            ).fetchone()
            customer = conn.execute(
                "SELECT * FROM customers WHERE customer_id=?", (row["customer_id"],)
            ).fetchone()
            shipment = conn.execute(
                "SELECT * FROM shipments WHERE shipment_id=?", (row["shipment_id"],)
            ).fetchone()
            acceptance = conn.execute(
                "SELECT * FROM acceptances WHERE acceptance_id=?", (row["acceptance_id"],)
            ).fetchone()
            correction = conn.execute(
                "SELECT * FROM correction_drafts WHERE invoice_id=? ORDER BY version DESC LIMIT 1",
                (invoice_id,),
            ).fetchone()
            correction_comments = (
                conn.execute(
                    "SELECT comment_id,reviewer_email,comment,created_at "
                    "FROM correction_draft_comments WHERE draft_id=? ORDER BY created_at",
                    (correction["draft_id"],),
                ).fetchall()
                if correction
                else []
            )
            reviewer_evidence = conn.execute(
                "SELECT document_id,invoice_id,document_type,original_filename,size_bytes,"
                "reviewer_email,attestation_json,created_at FROM reviewer_evidence WHERE invoice_id=? "
                "ORDER BY created_at DESC",
                (invoice_id,),
            ).fetchall()
            duplicate = conn.execute(
                "SELECT 1 FROM invoices WHERE customer_id=? AND invoice_number=? "
                "AND invoice_id<? LIMIT 1",
                (row["customer_id"], row["invoice_number"], invoice_id),
            ).fetchone()
        result["po"] = dict(po) if po else None
        # check this condition before deciding what to do next.
        if result["po"]:
            result["po"]["lines"] = json.loads(result["po"].pop("lines_json"))
        result["customer"] = dict(customer) if customer else None
        # check this condition before deciding what to do next.
        if result["customer"]:
            result["customer"]["payment_history"] = json.loads(
                result["customer"]["payment_history"]
            )
        result["shipment"] = dict(shipment) if shipment else None
        #  check this condition before deciding what to do next.
        if result["shipment"]:
            result["shipment"]["lines"] = json.loads(result["shipment"].pop("lines_json"))
        result["acceptance"] = dict(acceptance) if acceptance else None
        result["labels"] = ["duplicate_invoice"] if duplicate else []
        result["correction_draft"] = self._correction_draft_dict(correction) if correction else None
        if result["correction_draft"]:
            result["correction_draft"]["comments"] = [dict(item) for item in correction_comments]
        result["reviewer_evidence"] = [
            self._reviewer_evidence_dict(item) for item in reviewer_evidence
        ]
        self._apply_attested_evidence(result)
        return result

    
    @staticmethod
    # turn a SQLite row into a dictionary and decode the line items stored as JSON.
    def _invoice_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["lines"] = json.loads(data.pop("lines_json"))
        data["acceptance_received"] = bool(data["acceptance_received"])
        return data

    @staticmethod
    def _correction_draft_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for field in ("original_json", "proposed_json", "validation_json"):
            if data[field] is not None:
                data[field.removesuffix("_json")] = json.loads(data.pop(field))
            else:
                data.pop(field)
        return data

    @staticmethod
    def _reviewer_evidence_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["attestation"] = json.loads(data.pop("attestation_json"))
        data["url"] = (
            f"/api/invoices/{data['invoice_id']}/evidence/{data['document_id']}"
        )
        return data

    @staticmethod
    def _apply_attested_evidence(invoice: dict[str, Any]) -> None:
        acceptance_verified = bool(
            invoice["acceptance"]
            and invoice["acceptance"].get("signed")
            and invoice["acceptance_received"]
        )
        shipment_verified = invoice["shipment"] is not None
        for item in invoice["reviewer_evidence"]:
            attestation = item["attestation"]
            if not acceptance_verified and item["document_type"] == "acceptance_certificate" and (
                attestation.get("invoice_matches") and attestation.get("signed")
            ):
                invoice["acceptance_id"] = f"REVIEW-{item['document_id'][:8]}"
                invoice["acceptance_received"] = True
                invoice["acceptance"] = {
                    "acceptance_id": invoice["acceptance_id"],
                    "invoice_id": invoice["invoice_id"],
                    "signed": True,
                    "document_path": item["url"],
                    "document_id": item["document_id"],
                    "source": "reviewer_upload",
                }
                acceptance_verified = True
            if not shipment_verified and item["document_type"] == "shipment_record" and (
                attestation.get("invoice_matches")
                and attestation.get("po_matches")
                and attestation.get("shipment_reference")
            ):
                invoice["shipment_id"] = attestation["shipment_reference"]
                invoice["shipment"] = {
                    "shipment_id": attestation["shipment_reference"],
                    "po_number": invoice["po_number"],
                    "lines": [],
                    "document_id": item["document_id"],
                    "source": "reviewer_upload",
                }
                shipment_verified = True

    # return the current static correction suggestion.
    def get_correction_draft(self, invoice_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM correction_drafts WHERE invoice_id=? ORDER BY version DESC LIMIT 1",
                (invoice_id,),
            ).fetchone()
            comments = (
                conn.execute(
                    "SELECT comment_id,reviewer_email,comment,created_at "
                    "FROM correction_draft_comments WHERE draft_id=? ORDER BY created_at",
                    (row["draft_id"],),
                ).fetchall()
                if row
                else []
            )
        if not row:
            return None
        draft = self._correction_draft_dict(row)
        draft["comments"] = [dict(item) for item in comments]
        return draft

    # create a static correction suggestion once for the invoice.
    def create_correction_draft(
        self,
        invoice_id: str,
        original: dict[str, Any],
        proposed: dict[str, Any],
        created_by: str,
    ) -> dict[str, Any]:
        now = datetime.now(UTC).isoformat()
        with self.connection() as conn:
            latest = conn.execute(
                "SELECT * FROM correction_drafts WHERE invoice_id=? ORDER BY version DESC LIMIT 1",
                (invoice_id,),
            ).fetchone()
            if latest and latest["status"] not in {"released", "superseded"}:
                return self._correction_draft_dict(latest)
            version = (latest["version"] + 1) if latest else 1
            draft_id = str(uuid4())
            conn.execute(
                "INSERT INTO correction_drafts(draft_id,invoice_id,version,status,original_json,"
                "proposed_json,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    draft_id,
                    invoice_id,
                    version,
                    "draft",
                    json.dumps(original, default=str),
                    json.dumps(proposed, default=str),
                    created_by,
                    now,
                    now,
                ),
            )
            self._audit(
                conn,
                created_by,
                "correction_draft_created",
                "correction_draft",
                draft_id,
                {"invoice_id": invoice_id, "version": version, "proposed": proposed},
            )
            row = conn.execute(
                "SELECT * FROM correction_drafts WHERE draft_id=?", (draft_id,)
            ).fetchone()
        return self._correction_draft_dict(row)

    # save reviewer comments separately without changing the suggested invoice.
    def add_correction_draft_comment(
        self, invoice_id: str, reviewer_email: str, comment: str
    ) -> dict[str, Any]:
        now = datetime.now(UTC).isoformat()
        comment_id = str(uuid4())
        with self.connection() as conn:
            draft = conn.execute(
                "SELECT * FROM correction_drafts WHERE invoice_id=? ORDER BY version DESC LIMIT 1",
                (invoice_id,),
            ).fetchone()
            if not draft:
                raise KeyError(invoice_id)
            conn.execute(
                "INSERT INTO correction_draft_comments(comment_id,draft_id,invoice_id,"
                "reviewer_email,comment,created_at) VALUES(?,?,?,?,?,?)",
                (comment_id, draft["draft_id"], invoice_id, reviewer_email, comment, now),
            )
            self._audit(
                conn,
                reviewer_email,
                "correction_draft_comment_added",
                "correction_draft",
                draft["draft_id"],
                {"invoice_id": invoice_id, "comment_id": comment_id, "comment": comment},
            )
            row = conn.execute(
                "SELECT comment_id,reviewer_email,comment,created_at "
                "FROM correction_draft_comments WHERE comment_id=?",
                (comment_id,),
            ).fetchone()
        return dict(row)

    # store a local PDF attachment and reviewer attestations without exposing its file path.
    def save_reviewer_evidence(
        self,
        document_id: str,
        invoice_id: str,
        document_type: str,
        original_filename: str,
        storage_path: str,
        size_bytes: int,
        content_sha256: str,
        reviewer_email: str,
        attestation: dict[str, Any],
    ) -> dict[str, Any]:
        now = datetime.now(UTC).isoformat()
        with self.connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM invoices WHERE invoice_id=?", (invoice_id,)
            ).fetchone():
                raise KeyError(invoice_id)
            conn.execute(
                "INSERT INTO reviewer_evidence(document_id,invoice_id,document_type,"
                "original_filename,storage_path,size_bytes,content_sha256,reviewer_email,"
                "attestation_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    document_id,
                    invoice_id,
                    document_type,
                    Path(original_filename).name,
                    storage_path,
                    size_bytes,
                    content_sha256,
                    reviewer_email,
                    json.dumps(attestation),
                    now,
                ),
            )
            self._audit(
                conn,
                reviewer_email,
                "reviewer_evidence_attached",
                "invoice",
                invoice_id,
                {
                    "document_id": document_id,
                    "document_type": document_type,
                    "filename": Path(original_filename).name,
                    "size_bytes": size_bytes,
                    "content_sha256": content_sha256,
                    "attestation": attestation,
                },
            )
            row = conn.execute(
                "SELECT document_id,invoice_id,document_type,original_filename,size_bytes,"
                "reviewer_email,attestation_json,created_at FROM reviewer_evidence "
                "WHERE document_id=?",
                (document_id,),
            ).fetchone()
        return self._reviewer_evidence_dict(row)

    # return a path only for an attachment linked to the requested invoice.
    def get_reviewer_evidence_path(self, invoice_id: str, document_id: str) -> Path | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT storage_path FROM reviewer_evidence "
                "WHERE invoice_id=? AND document_id=?",
                (invoice_id, document_id),
            ).fetchone()
        return Path(row["storage_path"]) if row else None

    # save the agent check and add it to the audit trail.
    def save_prebill(self, invoice_id: str, result: dict[str, Any]) -> None:
        #  use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            latest_correction = conn.execute(
                "SELECT status FROM correction_drafts WHERE invoice_id=? "
                "ORDER BY version DESC LIMIT 1",
                (invoice_id,),
            ).fetchone()
            if not latest_correction or latest_correction["status"] not in {"passed", "released"}:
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

    # only release a passed invoice, and I record the owner approval.
    def approve_invoice(self, invoice_id: str, owner: str, note: str | None) -> None:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            row = conn.execute(
                "SELECT status FROM invoice_reviews WHERE invoice_id=?", (invoice_id,)
            ).fetchone()
            #  check this condition before deciding what to do next.
            if not conn.execute(
                "SELECT 1 FROM invoices WHERE invoice_id=?", (invoice_id,)
            ).fetchone():
                raise KeyError(invoice_id)
            #  check whether this value matches what I need here.
            if not row or row["status"] != "passed":
                raise ValueError("Only a passed invoice can be approved for release.")
            correction = conn.execute(
                "SELECT draft_id,status FROM correction_drafts WHERE invoice_id=? "
                "ORDER BY version DESC LIMIT 1",
                (invoice_id,),
            ).fetchone()
            if correction and correction["status"] != "passed":
                raise ValueError("Only a passed correction proposal can be released.")
            conn.execute(
                "UPDATE invoice_reviews SET status='released',updated_at=? WHERE invoice_id=?",
                (datetime.now(UTC).isoformat(), invoice_id),
            )
            if correction:
                conn.execute(
                    "UPDATE correction_drafts SET status='released',updated_at=? WHERE draft_id=?",
                    (datetime.now(UTC).isoformat(), correction["draft_id"]),
                )
            self._audit(
                conn, owner, "invoice_release_approved", "invoice", invoice_id, {"note": note}
            )

    # collect released overdue invoices and the latest customer state for the daily sweep.
    def collections_inputs(self) -> list[dict[str, Any]]:
        today = date.today()
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            rows = conn.execute("""SELECT i.*, c.name, c.region, c.payment_history, c.state_json,
                (SELECT d.action FROM collection_drafts d WHERE d.invoice_id=i.invoice_id
                 ORDER BY d.created_at DESC LIMIT 1) AS last_action,
                (SELECT d.status FROM collection_drafts d WHERE d.invoice_id=i.invoice_id
                 ORDER BY d.created_at DESC LIMIT 1) AS last_draft_status,
                (SELECT d.created_at FROM collection_drafts d WHERE d.invoice_id=i.invoice_id
                 ORDER BY d.created_at DESC LIMIT 1) AS last_draft_at
                FROM invoices i JOIN customers c ON c.customer_id=i.customer_id
                JOIN invoice_reviews r ON r.invoice_id=i.invoice_id
                WHERE r.status='released' ORDER BY i.due_date""").fetchall()
        records = []
        #  go through each item one at a time.
        for row in rows:
            due = date.fromisoformat(row["due_date"])
            records.append(
                {
                    "invoice_id": row["invoice_id"],
                    "customer_id": row["customer_id"],
                    "customer_name": row["name"],
                    "region": row["region"],
                    "due_date": due,
                    "days_overdue": max(0, (today - due).days),
                    "payment_history": json.loads(row["payment_history"]),
                    "state": json.loads(row["state_json"]),
                    "stated_total": row["stated_total"],
                    "last_action": row["last_action"],
                    "last_draft_status": row["last_draft_status"],
                    "last_draft_at": row["last_draft_at"],
                }
            )
        return records

    # persist each draft and write an audit event, but do not send anything.
    def save_collection_drafts(self, drafts: list[dict[str, Any]]) -> None:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            # go through each item one at a time.
            for row in drafts:
                conn.execute(
                    """INSERT INTO collection_drafts(
                    draft_id,customer_id,invoice_id,action,risk_score,days_overdue,
                    ageing_bucket,dso_days,message,risk_rationale,calculation_working,status,
                    created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row["draft_id"],
                        row["customer_id"],
                        row["invoice_id"],
                        row["action"],
                        row["risk_score"],
                        row["days_overdue"],
                        row["ageing_bucket"],
                        row["dso_days"],
                        row["message"],
                        row.get("risk_rationale", ""),
                        row.get("calculation_working", ""),
                        row.get("status", "pending_approval"),
                        datetime.now(UTC).isoformat(),
                    ),
                )
                self._audit(
                    conn,
                    "agent",
                    "collection_draft_created",
                    "collection_draft",
                    row["draft_id"],
                    row,
                )

    # return the saved drafts, newest first.
    def list_collection_drafts(self) -> list[dict[str, Any]]:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM collection_drafts ORDER BY created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    # mark a draft as approved or sent, while keeping delivery simulated.
    def approve_collection_draft(self, draft_id: str, owner: str, note: str | None) -> None:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            row = conn.execute(
                "SELECT status,action FROM collection_drafts WHERE draft_id=?", (draft_id,)
            ).fetchone()
            #check this condition before deciding what to do next.
            if not row:
                raise KeyError(draft_id)
            # check whether this value matches what I need here.
            if row["status"] != "pending_approval":
                raise ValueError("This draft is not awaiting approval.")
            status = "approved_task" if row["action"] == "call_task" else "sent_mock"
            conn.execute(
                "UPDATE collection_drafts SET status=? WHERE draft_id=?", (status, draft_id)
            )
            self._audit(
                conn,
                owner,
                "call_task_approved"
                # check whether this value matches what I need here.
                if row["action"] == "call_task"
                else "message_approved_sent_to_test_inbox",
                "collection_draft",
                draft_id,
                {
                    "note": note,
                    "delivery": "internal_task" if row["action"] == "call_task" else "mock_only",
                },
            )

    # fetch one customer reply from the database.
    def get_reply(self, reply_id: str) -> dict[str, Any] | None:
        # I use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM replies WHERE reply_id=?", (reply_id,)).fetchone()
        return dict(row) if row else None

    # store the reply classification and update the customer state so collections can react.
    def save_reply_result(self, reply_id: str, customer_id: str, result: dict[str, Any]) -> None:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            conn.execute(
                "UPDATE replies SET classification=?, processed_at=? WHERE reply_id=?",
                (result["classification"], datetime.now(UTC).isoformat(), reply_id),
            )
            customer = conn.execute(
                "SELECT state_json FROM customers WHERE customer_id=?", (customer_id,)
            ).fetchone()
            # check this condition before deciding what to do next.
            if not customer:
                raise KeyError(customer_id)
            state = json.loads(customer["state_json"])
            state.update(
                {
                    "last_reply_kind": result["classification"],
                    "last_reply_at": datetime.now(UTC).isoformat(),
                    "next_action": result["next_action"],
                }
            )
            # check this condition before deciding what to do next.
            if result.get("promise_date"):
                state["promise_date"] = result["promise_date"]
            conn.execute(
                "UPDATE customers SET state_json=? WHERE customer_id=?",
                (json.dumps(state), customer_id),
            )
            self._audit(conn, "agent", "customer_reply_processed", "reply", reply_id, result)

    # gather the counts shown across the dashboard.
    def dashboard(self) -> dict[str, Any]:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            counts = {
                row["status"]: row["count"]
                # go through each item one at a time.
                for row in conn.execute(
                    """SELECT COALESCE(r.status,'pending') AS status,COUNT(*) AS count
                    FROM invoices i LEFT JOIN invoice_reviews r ON r.invoice_id=i.invoice_id
                    GROUP BY COALESCE(r.status,'pending')"""
                ).fetchall()
            }
            pending = conn.execute(
                "SELECT COUNT(*) FROM collection_drafts WHERE status='pending_approval'"
            ).fetchone()[0]
            audit_count = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
            customer_count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        return {
            "invoice_counts": counts,
            "pending_message_approvals": pending,
            "audit_events": audit_count,
            "customers": customer_count,
        }

    # read recent audit events and decode their stored detail payload.
    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        # use the database connection only inside this block so it closes cleanly.
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        output = [dict(row) for row in rows]
        # go through each item one at a time.
        for row in output:
            row["detail"] = json.loads(row.pop("detail_json"))
        return output

    
    @staticmethod
    # append one clear audit event for a write action.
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
