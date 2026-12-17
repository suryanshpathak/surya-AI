import sqlite3
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver


def normalize_postgres_url(url: str) -> str:
    """Normalize postgres:// URLs, safely encode password characters (like '@'), and ensure SSL for cloud hosts."""
    cleaned = url.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://") :]
    if not cleaned.startswith("postgresql://"):
        return cleaned

    rest = cleaned[len("postgresql://") :]
    # Split path/query from authority
    slash_idx = rest.find("/")
    authority = rest[:slash_idx] if slash_idx != -1 else rest
    suffix = rest[slash_idx:] if slash_idx != -1 else ""

    if "@" in authority:
        userinfo, hostport = authority.rsplit("@", 1)
        if ":" in userinfo:
            user, raw_pw = userinfo.split(":", 1)
            encoded_pw = quote(unquote(raw_pw), safe="")
            authority = f"{user}:{encoded_pw}@{hostport}"

    normalized = f"postgresql://{authority}{suffix}"
    if ("supabase.co" in normalized or "neon.tech" in normalized) and "sslmode=" not in normalized:
        sep = "&" if "?" in normalized else "?"
        normalized = f"{normalized}{sep}sslmode=require"
    return normalized


_PG_POOL_LOCK = threading.Lock()
_PG_POOLS: dict[str, tuple[ConnectionPool, int]] = {}


def _acquire_pg_pool(url: str) -> ConnectionPool:
    with _PG_POOL_LOCK:
        if url in _PG_POOLS:
            pool, count = _PG_POOLS[url]
            _PG_POOLS[url] = (pool, count + 1)
            return pool
        pool = ConnectionPool(
            conninfo=url,
            min_size=1,
            max_size=5,
            kwargs={"row_factory": dict_row, "prepare_threshold": 0},
        )
        _PG_POOLS[url] = (pool, 1)
        return pool


def _release_pg_pool(url: str) -> None:
    with _PG_POOL_LOCK:
        entry = _PG_POOLS.get(url)
        if not entry:
            return
        pool, count = entry
        if count <= 1:
            _PG_POOLS.pop(url, None)
            pool.close()
        else:
            _PG_POOLS[url] = (pool, count - 1)


class Database:
    """Unified thread-safe database wrapper supporting SQLite (local) and PostgreSQL (production)."""

    def __init__(self, db_path: Path | None = None, database_url: str = "") -> None:
        self.database_url = normalize_postgres_url(database_url)
        self.is_postgres = self.database_url.startswith("postgresql://")
        self.db_path = db_path
        self._lock = threading.RLock()
        self._sqlite_conn: sqlite3.Connection | None = None
        self._pg_pool: ConnectionPool | None = None

        if self.is_postgres:
            self._pg_pool = _acquire_pg_pool(self.database_url)
        else:
            if db_path is None:
                raise ValueError("db_path is required when database_url is not set.")
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._sqlite_conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
            self._sqlite_conn.row_factory = sqlite3.Row
            self._sqlite_conn.execute("PRAGMA journal_mode=WAL;")

    @property
    def auto_id_col(self) -> str:
        return "SERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"

    @property
    def blob_col(self) -> str:
        return "BYTEA" if self.is_postgres else "BLOB"

    def _adapt(self, sql: str) -> str:
        if not self.is_postgres:
            return sql
        return sql.replace("?", "%s")

    def execute(self, sql: str, params: tuple[Any, ...] = (), commit: bool = False) -> int:
        query = self._adapt(sql)
        if self.is_postgres:
            assert self._pg_pool is not None
            with self._pg_pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    rc = cur.rowcount
                if commit:
                    conn.commit()
                return rc

        assert self._sqlite_conn is not None
        with self._lock:
            cur = self._sqlite_conn.execute(query, params)
            if commit:
                self._sqlite_conn.commit()
            return cur.rowcount

    def insert_returning_id(self, sql: str, params: tuple[Any, ...], id_col: str) -> int:
        if self.is_postgres:
            assert self._pg_pool is not None
            query = self._adapt(sql).rstrip().rstrip(";") + f" RETURNING {id_col}"
            with self._pg_pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    row = cur.fetchone()
                conn.commit()
                return int(row[id_col]) if row else 0

        assert self._sqlite_conn is not None
        with self._lock:
            cur = self._sqlite_conn.execute(sql, params)
            self._sqlite_conn.commit()
            return int(cur.lastrowid or 0)

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        query = self._adapt(sql)
        if self.is_postgres:
            assert self._pg_pool is not None
            with self._pg_pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    row = cur.fetchone()
                return dict(row) if row else None

        assert self._sqlite_conn is not None
        with self._lock:
            row = self._sqlite_conn.execute(query, params).fetchone()
            return dict(row) if row else None

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        query = self._adapt(sql)
        if self.is_postgres:
            assert self._pg_pool is not None
            with self._pg_pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    rows = cur.fetchall()
                return [dict(r) for r in rows]

        assert self._sqlite_conn is not None
        with self._lock:
            rows = self._sqlite_conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def ensure_column(self, table: str, column: str, col_def: str) -> None:
        if self.is_postgres:
            self.execute(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {col_def}",
                commit=True,
            )
            return

        cols = {row["name"] for row in self.fetchall(f"PRAGMA table_info({table})")}
        if column not in cols:
            self.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}", commit=True)

    def table_exists(self, table: str) -> bool:
        if self.is_postgres:
            row = self.fetchone(
                "SELECT 1 AS ok FROM information_schema.tables WHERE table_schema = 'public' AND table_name = ?",
                (table,),
            )
            return row is not None
        row = self.fetchone(
            "SELECT 1 AS ok FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        )
        return row is not None

    def close(self) -> None:
        if self._pg_pool is not None:
            _release_pg_pool(self.database_url)
            self._pg_pool = None
        if self._sqlite_conn is not None:
            self._sqlite_conn.close()
            self._sqlite_conn = None


def create_checkpointer(db_path: Path | None, database_url: str = "") -> tuple[Any, Any]:
    """Create and initialize a persistent LangGraph checkpointer (PostgresSaver or SqliteSaver)."""
    url = normalize_postgres_url(database_url)
    if url.startswith("postgresql://"):
        pool = ConnectionPool(
            conninfo=url,
            min_size=1,
            max_size=3,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        checkpointer = PostgresSaver(pool)
        checkpointer.setup()
        return checkpointer, pool

    if db_path is None:
        raise ValueError("db_path is required when database_url is not set.")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    checkpointer = SqliteSaver(conn)
    checkpointer.setup()
    return checkpointer, conn
