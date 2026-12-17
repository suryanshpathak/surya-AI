import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from langgraph.checkpoint.sqlite import SqliteSaver


class SessionStore:
    """Persists user-scoped chat session metadata (title, topic, timestamps) in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(chat_sessions)").fetchall()
        }
        if "user_id" not in cols:
            self._conn.execute(
                "ALTER TABLE chat_sessions ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
            )
        self._conn.commit()

    def upsert_session(
        self,
        session_id: str,
        title: str,
        topic: str = "",
        user_id: str = "",
    ) -> None:
        """Create or update session metadata owned by user_id."""
        now = datetime.now(timezone.utc).isoformat()
        existing = self.get_session(session_id)
        final_title = existing["title"] if existing and existing["title"] != "New Chat" else title
        self._conn.execute(
            """
            INSERT INTO chat_sessions (session_id, user_id, title, topic, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                title = excluded.title,
                topic = excluded.topic,
                updated_at = excluded.updated_at
            """,
            (session_id, user_id, final_title[:80], topic, now),
        )
        self._conn.commit()

    def rename_session(self, session_id: str, user_id: str, new_title: str) -> bool:
        """Rename a session owned by user_id."""
        clean = new_title.strip()[:80]
        if not clean:
            return False
        cur = self._conn.execute(
            "UPDATE chat_sessions SET title = ? WHERE session_id = ? AND user_id = ?",
            (clean, session_id, user_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def list_sessions(self, user_id: str | None = None, query: str = "") -> list[dict]:
        """Return sessions ordered by most recently updated, optionally filtered."""
        q = query.strip()
        if user_id is None:
            rows = self._conn.execute(
                "SELECT session_id, user_id, title, topic, updated_at "
                "FROM chat_sessions ORDER BY updated_at DESC"
            ).fetchall()
        elif q:
            like = f"%{q}%"
            rows = self._conn.execute(
                "SELECT session_id, user_id, title, topic, updated_at "
                "FROM chat_sessions WHERE user_id = ? AND (title LIKE ? OR topic LIKE ?) "
                "ORDER BY updated_at DESC",
                (user_id, like, like),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT session_id, user_id, title, topic, updated_at "
                "FROM chat_sessions WHERE user_id = ? ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_session(self, session_id: str, user_id: str | None = None) -> dict | None:
        """Return a single session metadata row (enforcing user_id ownership if given)."""
        if user_id is None:
            row = self._conn.execute(
                "SELECT session_id, user_id, title, topic, updated_at "
                "FROM chat_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT session_id, user_id, title, topic, updated_at "
                "FROM chat_sessions WHERE session_id = ? AND user_id = ?",
                (session_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    def delete_session(self, session_id: str, user_id: str | None = None) -> bool:
        """Delete session metadata and LangGraph checkpoints if owned by user_id."""
        if user_id is not None and self.get_session(session_id, user_id=user_id) is None:
            return False

        self._conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))
        for table in ("checkpoints", "writes"):
            exists = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if exists:
                self._conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (session_id,))
        self._conn.commit()
        return True

    def close(self) -> None:
        self._conn.close()


class MemoryStore:
    """Stores persistent cross-chat facts and preferences per user."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_memories (
                memory_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                fact TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def add_memory(self, user_id: str, fact: str) -> dict:
        clean = fact.strip()[:300]
        if not clean:
            raise ValueError("Memory fact cannot be empty.")
        existing = self._conn.execute(
            "SELECT memory_id, fact, created_at FROM user_memories WHERE user_id = ? AND LOWER(fact) = LOWER(?)",
            (user_id, clean),
        ).fetchone()
        if existing:
            return dict(existing)

        memory_id = uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            "INSERT INTO user_memories (memory_id, user_id, fact, created_at) VALUES (?, ?, ?, ?)",
            (memory_id, user_id, clean, now),
        )
        self._conn.commit()
        return {"memory_id": memory_id, "fact": clean, "created_at": now}

    def list_memories(self, user_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT memory_id, fact, created_at FROM user_memories WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_memory(self, user_id: str, memory_id: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM user_memories WHERE memory_id = ? AND user_id = ?",
            (memory_id, user_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        self._conn.close()


class UsageStore:
    """Logs token usage and request counts per user in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usage_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def log_usage(
        self,
        user_id: str,
        session_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            INSERT INTO usage_logs (user_id, session_id, prompt_tokens, completion_tokens, total_tokens, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, session_id, prompt_tokens, completion_tokens, total_tokens, now),
        )
        self._conn.commit()

    def get_user_summary(self, user_id: str) -> dict[str, int]:
        row = self._conn.execute(
            """
            SELECT
                COUNT(*) AS requests,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(total_tokens), 0) AS total_tokens
            FROM usage_logs
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        return dict(row) if row else {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def close(self) -> None:
        self._conn.close()


class ShareStore:
    """Manages public read-only share links for user chat sessions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shared_chats (
                share_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL UNIQUE,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def create_or_get_share(self, session_id: str, user_id: str, title: str, topic: str = "") -> dict:
        row = self._conn.execute(
            "SELECT share_id, session_id, user_id, title, topic, created_at "
            "FROM shared_chats WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        ).fetchone()
        if row:
            return dict(row)

        share_id = uuid4().hex[:14]
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            INSERT INTO shared_chats (share_id, session_id, user_id, title, topic, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (share_id, session_id, user_id, title[:80], topic, now),
        )
        self._conn.commit()
        return {
            "share_id": share_id,
            "session_id": session_id,
            "user_id": user_id,
            "title": title[:80],
            "topic": topic,
            "created_at": now,
        }

    def get_share(self, share_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT share_id, session_id, user_id, title, topic, created_at "
            "FROM shared_chats WHERE share_id = ?",
            (share_id,),
        ).fetchone()
        return dict(row) if row else None

    def delete_share(self, session_id: str, user_id: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM shared_chats WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        self._conn.close()


class FeedbackStore:
    """Stores thumbs-up / thumbs-down ratings on assistant responses."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS message_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                message_index INTEGER NOT NULL,
                rating INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, user_id, message_index)
            )
            """
        )
        self._conn.commit()

    def set_feedback(self, session_id: str, user_id: str, message_index: int, rating: int) -> None:
        if rating not in (1, -1):
            raise ValueError("Rating must be 1 (thumbs up) or -1 (thumbs down).")
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            INSERT INTO message_feedback (session_id, user_id, message_index, rating, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(session_id, user_id, message_index) DO UPDATE SET
                rating = excluded.rating,
                created_at = excluded.created_at
            """,
            (session_id, user_id, message_index, rating, now),
        )
        self._conn.commit()

    def get_session_feedback(self, session_id: str, user_id: str) -> dict[int, int]:
        rows = self._conn.execute(
            "SELECT message_index, rating FROM message_feedback WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        ).fetchall()
        return {int(r["message_index"]): int(r["rating"]) for r in rows}

    def admin_summary(self) -> dict[str, int]:
        row = self._conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN rating = 1 THEN 1 ELSE 0 END), 0) AS likes,
                COALESCE(SUM(CASE WHEN rating = -1 THEN 1 ELSE 0 END), 0) AS dislikes
            FROM message_feedback
            """
        ).fetchone()
        return dict(row) if row else {"likes": 0, "dislikes": 0}

    def close(self) -> None:
        self._conn.close()


def create_sqlite_checkpointer(db_path: Path) -> tuple[SqliteSaver, sqlite3.Connection]:
    """Create and initialize a persistent LangGraph SqliteSaver checkpointer in WAL mode."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    checkpointer = SqliteSaver(conn)
    checkpointer.setup()
    return checkpointer, conn


def create_sqlite_backup(db_path: Path, backups_dir: Path, keep_last: int = 10) -> Path:
    """Create an online SQLite snapshot in `backups_dir` and prune older backups."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    dest_path = backups_dir / f"chat_history_{stamp}.db"
    src = sqlite3.connect(str(db_path), timeout=10.0)
    dst = sqlite3.connect(str(dest_path), timeout=10.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    existing = sorted(backups_dir.glob("chat_history_*.db"), reverse=True)
    for old in existing[keep_last:]:
        old.unlink(missing_ok=True)
    return dest_path
