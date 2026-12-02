"""SQLite persistence and transaction management for the wallet service."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading
import time
from typing import Iterator, Optional

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    name TEXT,
    balance_paise INTEGER NOT NULL DEFAULT 0 CHECK (balance_paise >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK (type IN ('deposit', 'transfer')),
    from_account_id TEXT REFERENCES accounts(id),
    to_account_id TEXT NOT NULL REFERENCES accounts(id),
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL REFERENCES transactions(id),
    account_id TEXT NOT NULL REFERENCES accounts(id),
    delta_paise INTEGER NOT NULL CHECK (delta_paise != 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key TEXT PRIMARY KEY,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_account_id
    ON ledger_entries(account_id);

CREATE INDEX IF NOT EXISTS idx_transactions_from_account
    ON transactions(from_account_id);

CREATE INDEX IF NOT EXISTS idx_transactions_to_account
    ON transactions(to_account_id);
"""


class Database:
    """Manages SQLite connections, schema initialization, and ACID transactions."""

    def __init__(self, db_path: str = "wallet.db") -> None:
        self.db_path = db_path
        self._is_memory = db_path == ":memory:" or db_path.startswith("file::memory:")
        self._write_lock = threading.RLock()
        self._memory_conn: Optional[sqlite3.Connection] = None

        if not self._is_memory:
            parent = Path(db_path).parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)

        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        if self._is_memory:
            if self._memory_conn is None:
                conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                self._memory_conn = conn
            return self._memory_conn

        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def _init_schema(self) -> None:
        with self._write_lock:
            conn = self._open_connection()
            try:
                if not self._is_memory:
                    conn.execute("PRAGMA journal_mode = WAL")
                    # NORMAL in WAL mode is crash-safe without an fsync on every commit.
                    conn.execute("PRAGMA synchronous = NORMAL")
                conn.executescript(SCHEMA_SQL)
            finally:
                if not self._is_memory:
                    conn.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a read-only snapshot connection."""
        if self._is_memory:
            with self._write_lock:
                yield self._open_connection()
            return

        conn = self._open_connection()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute work inside an immediate serialized SQLite transaction."""
        with self._write_lock:
            conn = self._open_connection()
            begun = False
            try:
                for attempt in range(5):
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        begun = True
                        break
                    except sqlite3.OperationalError as exc:
                        msg = str(exc).lower()
                        if ("locked" in msg or "busy" in msg) and attempt < 4:
                            time.sleep(0.02 * (attempt + 1))
                            continue
                        raise

                yield conn
                conn.execute("COMMIT")
                begun = False
            except Exception:
                if begun:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            finally:
                if not self._is_memory:
                    conn.close()

    def close(self) -> None:
        """Close persistent in-memory connection if held."""
        with self._write_lock:
            if self._memory_conn is not None:
                self._memory_conn.close()
                self._memory_conn = None
