"""Tiny SQLite helper. One connection per call, run in a worker thread."""

import asyncio
import sqlite3
from collections.abc import Callable
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('learner', 'organizer'))
);
CREATE TABLE IF NOT EXISTS workshops (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    starts_on TEXT NOT NULL,
    capacity INTEGER NOT NULL CHECK (capacity > 0)
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workshop_id INTEGER NOT NULL REFERENCES workshops(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'confirmed',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL,
    workshop_id INTEGER,
    user_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page TEXT NOT NULL,
    text TEXT NOT NULL,
    user_id TEXT REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

SEED_USERS = [
    ("alice", "Alice", "learner"),
    ("bob", "Bob", "learner"),
    ("carol", "Carol", "learner"),
    ("dave", "Dave", "learner"),
    ("olivia", "Olivia", "organizer"),
]
SEED_WORKSHOPS = [
    (1, "Python Basics", "2026-03-10", 5),
    (2, "Docker Fundamentals", "2026-03-17", 2),
    (3, "Code Review Clinic", "2026-03-24", 1),
]


class Database:
    def __init__(self, path: str):
        self.path = path
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            if conn.execute("SELECT COUNT(*) FROM workshops").fetchone()[0] == 0:
                conn.executemany("INSERT INTO users VALUES (?, ?, ?)", SEED_USERS)
                conn.executemany("INSERT INTO workshops VALUES (?, ?, ?, ?)", SEED_WORKSHOPS)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _run(self, sql: str, params: tuple[Any, ...], write: bool) -> Any:
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(sql, params)
                return cur.lastrowid if write else [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    async def fetch_all(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._run, sql, params, False)

    async def fetch_one(self, sql: str, *params: Any) -> dict[str, Any] | None:
        rows = await self.fetch_all(sql, *params)
        return rows[0] if rows else None

    async def execute(self, sql: str, *params: Any) -> int:
        return await asyncio.to_thread(self._run, sql, params, True)

    def _run_transaction(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        conn = self._connect()
        conn.isolation_level = None  # explicit BEGIN/COMMIT below
        try:
            conn.execute("BEGIN IMMEDIATE")  # take the write lock before reading
            try:
                result = fn(conn)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
            return result
        finally:
            conn.close()

    async def transaction(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        """Run fn(conn) in a worker thread as one write transaction (check and write together)."""
        return await asyncio.to_thread(self._run_transaction, fn)
