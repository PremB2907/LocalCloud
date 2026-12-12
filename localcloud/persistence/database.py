from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS s3_buckets (
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (account_id, name)
);

CREATE TABLE IF NOT EXISTS s3_objects (
    account_id TEXT NOT NULL,
    bucket TEXT NOT NULL,
    key TEXT NOT NULL,
    etag TEXT NOT NULL,
    size INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    blob_path TEXT NOT NULL,
    last_modified TEXT NOT NULL,
    PRIMARY KEY (account_id, bucket, key),
    FOREIGN KEY (account_id, bucket) REFERENCES s3_buckets(account_id, name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS dynamodb_tables (
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    table_name TEXT NOT NULL,
    arn TEXT NOT NULL,
    key_schema_json TEXT NOT NULL,
    attr_defs_json TEXT NOT NULL,
    billing_mode TEXT NOT NULL DEFAULT 'PAY_PER_REQUEST',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at REAL NOT NULL,
    PRIMARY KEY (account_id, region, table_name)
);

CREATE TABLE IF NOT EXISTS dynamodb_items (
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    table_name TEXT NOT NULL,
    pk_key TEXT NOT NULL,
    sk_key TEXT NOT NULL DEFAULT '',
    item_json TEXT NOT NULL,
    PRIMARY KEY (account_id, region, table_name, pk_key, sk_key),
    FOREIGN KEY (account_id, region, table_name)
        REFERENCES dynamodb_tables(account_id, region, table_name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sqs_queues (
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    arn TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    PRIMARY KEY (account_id, region, name)
);

CREATE TABLE IF NOT EXISTS sqs_messages (
    message_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    queue_name TEXT NOT NULL,
    body TEXT NOT NULL,
    md5_of_body TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    message_attributes_json TEXT NOT NULL DEFAULT '{}',
    receipt_handle TEXT,
    visible_at REAL NOT NULL,
    sent_at REAL NOT NULL,
    receive_count INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (account_id, region, queue_name)
        REFERENCES sqs_queues(account_id, region, name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sns_topics (
    arn TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    name TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sns_subscriptions (
    arn TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    topic_arn TEXT NOT NULL,
    protocol TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (topic_arn) REFERENCES sns_topics(arn) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS logs_groups (
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    name TEXT NOT NULL,
    arn TEXT NOT NULL,
    retention_days INTEGER,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (account_id, region, name)
);

CREATE TABLE IF NOT EXISTS logs_streams (
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    group_name TEXT NOT NULL,
    stream_name TEXT NOT NULL,
    arn TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (account_id, region, group_name, stream_name),
    FOREIGN KEY (account_id, region, group_name)
        REFERENCES logs_groups(account_id, region, name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS logs_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    region TEXT NOT NULL,
    group_name TEXT NOT NULL,
    stream_name TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    ingestion_time_ms INTEGER NOT NULL,
    message TEXT NOT NULL,
    FOREIGN KEY (account_id, region, group_name, stream_name)
        REFERENCES logs_streams(account_id, region, group_name, stream_name) ON DELETE CASCADE
);
"""


class Database:
    """Thread-safe SQLite persistence manager using WAL mode."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        with self._init_lock:
            conn = self._get_conn()
            conn.executescript(SCHEMA_SQL)
            conn.commit()

    @contextmanager
    def transaction(self):
        conn = self._get_conn()
        depth = getattr(self._local, "tx_depth", 0)
        self._local.tx_depth = depth + 1
        sp_name = f"sp_{depth}"
        if depth > 0:
            conn.execute(f"SAVEPOINT {sp_name}")
        try:
            yield conn
            if depth == 0:
                conn.commit()
            else:
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
        except Exception:
            if depth == 0:
                conn.rollback()
            else:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            raise
        finally:
            self._local.tx_depth = depth

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

