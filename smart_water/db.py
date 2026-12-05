"""SQLite application store: readings, bills, complaints, risk cases,
incidents, notifications and audit history (design section 7).

The billing and complaint systems remain the source of truth; this store holds
the AI layer's recommendations, reviews and audit trail.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    event_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    timestamp_ist TEXT NOT NULL,
    meter_reading_kl REAL,
    usage_kl REAL,
    status TEXT NOT NULL,              -- valid | missing_value | missing_interval | negative_usage
    risk_score REAL,
    alert_type TEXT,
    case_id INTEGER,
    ingested_at TEXT NOT NULL,
    UNIQUE (customer_id, timestamp_ist)
);
CREATE TABLE IF NOT EXISTS quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT, customer_id TEXT, timestamp_ist TEXT, meter_reading_kl REAL,
    reason TEXT, received_at TEXT
);
CREATE TABLE IF NOT EXISTS bills (
    bill_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    billing_month TEXT NOT NULL,
    payload TEXT NOT NULL,
    decision TEXT NOT NULL,
    error_type TEXT NOT NULL,
    status TEXT NOT NULL,              -- on_hold | released | corrected
    validation TEXT NOT NULL,
    case_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS complaints (
    complaint_id TEXT PRIMARY KEY,
    customer_id TEXT,
    created_at_ist TEXT NOT NULL,
    bill_id TEXT,
    text_redacted TEXT NOT NULL,
    category TEXT, confidence REAL, team TEXT,
    urgent INTEGER, needs_manual_triage INTEGER,
    incident_id TEXT,
    status TEXT NOT NULL,              -- open | closed | exception | spam | duplicate | irrelevant
    status_reason TEXT,
    routing TEXT,
    history TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_complaints_cat_time ON complaints (category, created_at_ist);
CREATE TABLE IF NOT EXISTS risk_cases (
    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_type TEXT NOT NULL,           -- consumption | billing
    customer_id TEXT NOT NULL,
    bill_id TEXT,
    severity TEXT NOT NULL,            -- high | medium | low
    status TEXT NOT NULL,              -- open | confirmed | inspection_requested | resolved | dismissed
    risk_score REAL,
    alert_type TEXT,
    first_event_at TEXT, last_event_at TEXT,
    alert_count INTEGER NOT NULL DEFAULT 1,
    recommended_action TEXT,
    reasons TEXT NOT NULL,
    evidence TEXT NOT NULL,
    model_version TEXT,
    disposition TEXT, disposition_reason TEXT, reviewed_by TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    team TEXT NOT NULL,
    status TEXT NOT NULL,              -- candidate | confirmed | investigating | fixed | verified | closed | rejected
    title TEXT NOT NULL,
    resolution_note TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    first_ticket_at TEXT, last_ticket_at TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    message TEXT NOT NULL,
    related_type TEXT, related_id TEXT,
    approved_by TEXT NOT NULL,
    status TEXT NOT NULL,              -- queued (delivery is out of scope)
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details TEXT
);
"""

JSON_COLS = {"payload", "validation", "routing", "history", "reasons", "evidence", "details"}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL" if self.path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ---- helpers ---------------------------------------------------------
    @staticmethod
    def _row(r: sqlite3.Row | None) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        for k in JSON_COLS & d.keys():
            if d[k] is not None:
                d[k] = json.loads(d[k])
        return d

    def query(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [self._row(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        with self._lock:
            return self._row(self.conn.execute(sql, args).fetchone())

    def execute(self, sql: str, args=()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    def insert(self, table: str, row: dict) -> int:
        row = {k: (json.dumps(v, default=str) if k in JSON_COLS and v is not None else v) for k, v in row.items()}
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        return self.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", tuple(row.values()))

    def update(self, table: str, key_col: str, key, changes: dict) -> None:
        changes = {k: (json.dumps(v, default=str) if k in JSON_COLS and v is not None else v)
                   for k, v in changes.items()}
        sets = ", ".join(f"{k} = ?" for k in changes)
        self.execute(f"UPDATE {table} SET {sets} WHERE {key_col} = ?", (*changes.values(), key))

    def audit(self, actor: str, action: str, entity_type: str, entity_id, details: dict | None = None) -> None:
        self.insert("audit_log", {"at": now(), "actor": actor, "action": action, "entity_type": entity_type,
                                  "entity_id": str(entity_id), "details": details or {}})

    def reset(self) -> None:
        with self._lock:
            for t in ("readings", "quarantine", "bills", "complaints", "risk_cases", "incidents",
                      "notifications", "audit_log"):
                self.conn.execute(f"DELETE FROM {t}")
            self.conn.execute("DELETE FROM sqlite_sequence")
            self.conn.commit()
