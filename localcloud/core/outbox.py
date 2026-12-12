from __future__ import annotations

import json
import time
import uuid

from localcloud.persistence.database import Database


class TransactionalOutbox:
    """Durable transactional outbox with worker leases and deduplication."""

    def __init__(self, db: Database) -> None:
        self.db = db
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS outbox_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    causation_id TEXT DEFAULT '',
                    target TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at REAL NOT NULL,
                    worker_id TEXT DEFAULT '',
                    claim_time REAL,
                    lease_expires_at REAL,
                    delivery_id TEXT DEFAULT '',
                    completed_at REAL,
                    failure_reason TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbox_dedup (
                    delivery_id TEXT PRIMARY KEY,
                    processed_at REAL NOT NULL
                );
                """
            )

    def record(
        self,
        conn,
        event_type: str,
        source: str,
        account_id: str,
        region: str,
        target: str,
        payload: dict,
        correlation_id: str | None = None,
        causation_id: str = "",
    ) -> str:
        eid = str(uuid.uuid4())
        now = time.time()
        conn.execute(
            """
            INSERT INTO outbox_events
            (event_id, event_type, source, account_id, region, correlation_id, causation_id, target, payload_json, status, attempts, next_retry_at, delivery_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)
            """,
            (eid, event_type, source, account_id, region, correlation_id or eid, causation_id, target, json.dumps(payload), now, eid, now),
        )
        return eid

    def list_events(self, account_id: str | None = None, limit: int = 50) -> list[dict]:
        with self.db.transaction() as conn:
            if account_id:
                rows = conn.execute(
                    "SELECT * FROM outbox_events WHERE account_id=? ORDER BY created_at DESC LIMIT ?",
                    (account_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM outbox_events ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
