from __future__ import annotations

import sqlite3
import time
from pathlib import Path


class SQLiteStateStore:
    def __init__(self, *, db_path: str, ttl_seconds: int) -> None:
        self._db_path = Path(db_path)
        self._ttl_seconds = max(1, int(ttl_seconds))
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def get_action_replay(self, action_id: str) -> dict | None:
        self.prune_expired()
        row = self._conn.execute(
            """
            SELECT request_fingerprint, response_json, created_at, expires_at
            FROM action_replays
            WHERE action_id = ?
            """,
            (action_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "fingerprint": row[0],
            "response": row[1],
            "createdAt": row[2],
            "expiresAt": row[3],
        }

    def upsert_action_replay(self, *, action_id: str, request_fingerprint: str, response_json: str) -> None:
        now = int(time.time())
        expires = now + self._ttl_seconds
        self._conn.execute(
            """
            INSERT INTO action_replays (action_id, request_fingerprint, response_json, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(action_id) DO UPDATE SET
              request_fingerprint = excluded.request_fingerprint,
              response_json = excluded.response_json,
              created_at = excluded.created_at,
              expires_at = excluded.expires_at
            """,
            (action_id, request_fingerprint, response_json, now, expires),
        )
        self._conn.commit()

    def prune_expired(self) -> None:
        now = int(time.time())
        self._conn.execute("DELETE FROM action_replays WHERE expires_at <= ?", (now,))
        self._conn.commit()

    def get_approval_version(self) -> int:
        row = self._conn.execute("SELECT approval_version FROM approval_state WHERE id = 1").fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO approval_state (id, approval_version, updated_at) VALUES (1, 0, ?)", (int(time.time()),)
            )
            self._conn.commit()
            return 0
        return int(row[0])

    def set_approval_version(self, value: int) -> None:
        self._conn.execute(
            """
            INSERT INTO approval_state (id, approval_version, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              approval_version = excluded.approval_version,
              updated_at = excluded.updated_at
            """,
            (int(value), int(time.time())),
        )
        self._conn.commit()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS action_replays (
                action_id TEXT PRIMARY KEY,
                request_fingerprint TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_action_replays_expires_at ON action_replays (expires_at)"
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS approval_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                approval_version INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        self._conn.execute(
            "INSERT OR IGNORE INTO approval_state (id, approval_version, updated_at) VALUES (1, 0, ?)",
            (int(time.time()),),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
