"""Append-only, hash-chained audit log + invoice state, in SQLite.

Every event's hash covers the previous event's hash, so editing or deleting any past event breaks
`verify_chain()`. UPDATE/DELETE on the events table are also blocked by triggers.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from docintel.models import LedgerEntry

GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
  id TEXT PRIMARY KEY, doc_id TEXT, source_path TEXT, file_sha256 TEXT,
  status TEXT NOT NULL, outcome TEXT, vendor_id TEXT, invoice_number TEXT, invoice_date TEXT, total TEXT,
  required_role TEXT, approvals_required INTEGER, result_json TEXT, created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id TEXT NOT NULL, reviewer TEXT NOT NULL, role TEXT NOT NULL,
  action TEXT NOT NULL, reason TEXT NOT NULL, ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id TEXT, ts TEXT NOT NULL, actor TEXT NOT NULL,
  event_type TEXT NOT NULL, payload TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def _default(o: Any):
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    raise TypeError(type(o))


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default)


def _hash(prev: str, seq: int, invoice_id: str | None, ts: str, actor: str, etype: str, payload: str) -> str:
    return hashlib.sha256(f"{prev}|{seq}|{invoice_id}|{ts}|{actor}|{etype}|{payload}".encode()).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ------------------------------------------------------------ events
    def append(self, invoice_id: str | None, actor: str, event_type: str, payload: dict) -> str:
        body = canonical(payload)
        ts = now()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute("SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            prev, seq = (row["hash"], row["seq"] + 1) if row else (GENESIS, 1)
            h = _hash(prev, seq, invoice_id, ts, actor, event_type, body)
            self.conn.execute("INSERT INTO audit_events (seq, invoice_id, ts, actor, event_type, payload, prev_hash, hash)"
                              " VALUES (?,?,?,?,?,?,?,?)", (seq, invoice_id, ts, actor, event_type, body, prev, h))
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        return h

    def events(self, invoice_id: str | None = None) -> list[dict]:
        q = "SELECT * FROM audit_events" + (" WHERE invoice_id = ?" if invoice_id else "") + " ORDER BY seq"
        rows = self.conn.execute(q, (invoice_id,) if invoice_id else ()).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def verify_chain(self) -> tuple[bool, str]:
        prev = GENESIS
        for r in self.conn.execute("SELECT * FROM audit_events ORDER BY seq"):
            if r["prev_hash"] != prev:
                return False, f"event {r['seq']}: prev_hash does not link to event {r['seq'] - 1}"
            if _hash(prev, r["seq"], r["invoice_id"], r["ts"], r["actor"], r["event_type"], r["payload"]) != r["hash"]:
                return False, f"event {r['seq']}: content was modified after it was written"
            prev = r["hash"]
        return True, "chain intact"

    # ------------------------------------------------------------ invoices
    def upsert_invoice(self, **cols) -> None:
        cols.setdefault("updated_at", now())
        existing = self.conn.execute("SELECT id FROM invoices WHERE id = ?", (cols["id"],)).fetchone()
        if existing:
            sets = ", ".join(f"{k} = ?" for k in cols if k != "id")
            self.conn.execute(f"UPDATE invoices SET {sets} WHERE id = ?", [*(v for k, v in cols.items() if k != "id"), cols["id"]])
        else:
            cols.setdefault("created_at", cols["updated_at"])
            keys = ", ".join(cols)
            self.conn.execute(f"INSERT INTO invoices ({keys}) VALUES ({', '.join('?' * len(cols))})", list(cols.values()))

    def invoice(self, invoice_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["result"] = json.loads(d.pop("result_json") or "null")
        return d

    def list_invoices(self, statuses: list[str] | None = None) -> list[dict]:
        q = ("SELECT id, doc_id, status, outcome, vendor_id, invoice_number, total, required_role, approvals_required, "
             "created_at, updated_at, json_extract(result_json, '$.normalized.vendor_name') AS vendor_name, "
             "json_extract(result_json, '$.vendor.vendor_name') AS master_vendor_name, "
             "json_extract(result_json, '$.decision.approval_basis') IS NULL AS stale FROM invoices")
        args: list = []
        if statuses:
            q += f" WHERE status IN ({', '.join('?' * len(statuses))})"
            args = statuses
        return [dict(r) for r in self.conn.execute(q + " ORDER BY created_at", args)]

    def prior_invoices(self, exclude_id: str) -> list[LedgerEntry]:
        """Invoices already accepted into the system: candidates for duplicate detection."""
        rows = self.conn.execute(
            "SELECT * FROM invoices WHERE id != ? AND status NOT IN ('REJECTED', 'BLOCKED', 'SUPERSEDED') "
            "AND vendor_id IS NOT NULL AND invoice_number IS NOT NULL AND total IS NOT NULL AND invoice_date IS NOT NULL",
            (exclude_id,)).fetchall()
        return [LedgerEntry(vendor_id=r["vendor_id"], invoice_number=r["invoice_number"],
                            invoice_date=r["invoice_date"], total=r["total"], status=r["status"].lower(),
                            source=f"system:{r['id']}") for r in rows]

    # ------------------------------------------------------------ reviews
    def add_review(self, invoice_id: str, reviewer: str, role: str, action: str, reason: str) -> None:
        self.conn.execute("INSERT INTO reviews (invoice_id, reviewer, role, action, reason, ts) VALUES (?,?,?,?,?,?)",
                          (invoice_id, reviewer, role, action, reason, now()))

    def reviews(self, invoice_id: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM reviews WHERE invoice_id = ? ORDER BY id", (invoice_id,))]
