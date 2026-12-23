import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.db import Database, create_checkpointer


class SessionStore:
    """Persists user-scoped chat session metadata (title, topic, timestamps) in DB."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        self.db.ensure_column("chat_sessions", "user_id", "TEXT NOT NULL DEFAULT ''")
        self.db.ensure_column("chat_sessions", "is_pinned", "INTEGER NOT NULL DEFAULT 0")
        self.db.ensure_column("chat_sessions", "project_id", "TEXT NOT NULL DEFAULT ''")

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
        self.db.execute(
            """
            INSERT INTO chat_sessions (session_id, user_id, title, topic, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                title = excluded.title,
                topic = excluded.topic,
                updated_at = excluded.updated_at
            """,
            (session_id, user_id, final_title[:80], topic, now),
            commit=True,
        )

    def rename_session(self, session_id: str, user_id: str, new_title: str) -> bool:
        """Rename a session owned by user_id."""
        clean = new_title.strip()[:80]
        if not clean:
            return False
        rc = self.db.execute(
            "UPDATE chat_sessions SET title = ? WHERE session_id = ? AND user_id = ?",
            (clean, session_id, user_id),
            commit=True,
        )
        return rc > 0

    def set_pinned(self, session_id: str, user_id: str, pinned: bool) -> bool:
        """Pin or unpin a chat session owned by user_id."""
        rc = self.db.execute(
            "UPDATE chat_sessions SET is_pinned = ? WHERE session_id = ? AND user_id = ?",
            (1 if pinned else 0, session_id, user_id),
            commit=True,
        )
        return rc > 0

    def set_project(self, session_id: str, user_id: str, project_id: str) -> bool:
        """Assign or clear a chat folder/project for a session owned by user_id."""
        rc = self.db.execute(
            "UPDATE chat_sessions SET project_id = ? WHERE session_id = ? AND user_id = ?",
            ((project_id or "").strip(), session_id, user_id),
            commit=True,
        )
        return rc > 0

    def list_sessions(self, user_id: str | None = None, query: str = "", project_id: str = "") -> list[dict]:
        """Return sessions ordered with pinned chats first, then most recently updated."""
        q = query.strip()
        pid = (project_id or "").strip()
        if user_id is None:
            return self.db.fetchall(
                "SELECT session_id, user_id, title, topic, is_pinned, project_id, updated_at "
                "FROM chat_sessions ORDER BY is_pinned DESC, updated_at DESC"
            )
        if pid:
            return self.db.fetchall(
                "SELECT session_id, user_id, title, topic, is_pinned, project_id, updated_at "
                "FROM chat_sessions WHERE user_id = ? AND project_id = ? "
                "ORDER BY is_pinned DESC, updated_at DESC",
                (user_id, pid),
            )
        if q:
            like = f"%{q}%"
            return self.db.fetchall(
                "SELECT session_id, user_id, title, topic, is_pinned, project_id, updated_at "
                "FROM chat_sessions WHERE user_id = ? AND (LOWER(title) LIKE LOWER(?) OR LOWER(topic) LIKE LOWER(?)) "
                "ORDER BY is_pinned DESC, updated_at DESC",
                (user_id, like, like),
            )
        return self.db.fetchall(
            "SELECT session_id, user_id, title, topic, is_pinned, project_id, updated_at "
            "FROM chat_sessions WHERE user_id = ? ORDER BY is_pinned DESC, updated_at DESC",
            (user_id,),
        )

    def get_session(self, session_id: str, user_id: str | None = None) -> dict | None:
        """Return a single session metadata row (enforcing user_id ownership if given)."""
        if user_id is None:
            return self.db.fetchone(
                "SELECT session_id, user_id, title, topic, is_pinned, project_id, updated_at "
                "FROM chat_sessions WHERE session_id = ?",
                (session_id,),
            )
        return self.db.fetchone(
            "SELECT session_id, user_id, title, topic, is_pinned, project_id, updated_at "
            "FROM chat_sessions WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )

    def delete_session(self, session_id: str, user_id: str | None = None) -> bool:
        """Delete session metadata and LangGraph checkpoints if owned by user_id."""
        if user_id is not None and self.get_session(session_id, user_id=user_id) is None:
            return False

        self.db.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,), commit=True)
        for table in ("checkpoints", "writes", "checkpoint_blobs", "checkpoint_writes"):
            if self.db.table_exists(table):
                self.db.execute(f"DELETE FROM {table} WHERE thread_id = ?", (session_id,), commit=True)
        return True

    def close(self) -> None:
        self.db.close()


class MemoryStore:
    """Stores persistent cross-chat facts and preferences per user."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_memories (
                memory_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                fact TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )

    def add_memory(self, user_id: str, fact: str) -> dict:
        clean = fact.strip()[:300]
        if not clean:
            raise ValueError("Memory fact cannot be empty.")
        existing = self.db.fetchone(
            "SELECT memory_id, fact, created_at FROM user_memories WHERE user_id = ? AND LOWER(fact) = LOWER(?)",
            (user_id, clean),
        )
        if existing:
            return existing

        memory_id = uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO user_memories (memory_id, user_id, fact, created_at) VALUES (?, ?, ?, ?)",
            (memory_id, user_id, clean, now),
            commit=True,
        )
        return {"memory_id": memory_id, "fact": clean, "created_at": now}

    def list_memories(self, user_id: str) -> list[dict]:
        return self.db.fetchall(
            "SELECT memory_id, fact, created_at FROM user_memories WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def delete_memory(self, user_id: str, memory_id: str) -> bool:
        rc = self.db.execute(
            "DELETE FROM user_memories WHERE memory_id = ? AND user_id = ?",
            (memory_id, user_id),
            commit=True,
        )
        return rc > 0

    def close(self) -> None:
        self.db.close()


class NoteStore:
    """Stores private per-user project notes inside PostgreSQL or SQLite."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_notes (
                user_id TEXT NOT NULL,
                slug TEXT NOT NULL,
                content TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, slug)
            )
            """,
            commit=True,
        )

    def save_note(self, user_id: str, slug: str, content: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """
            INSERT INTO user_notes (user_id, slug, content, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, slug) DO UPDATE SET
                content = excluded.content,
                updated_at = excluded.updated_at
            """,
            (user_id, slug, content, now),
            commit=True,
        )

    def read_note(self, user_id: str, slug: str) -> str | None:
        row = self.db.fetchone(
            "SELECT content FROM user_notes WHERE user_id = ? AND slug = ?",
            (user_id, slug),
        )
        return row["content"] if row else None

    def list_notes(self, user_id: str) -> list[str]:
        rows = self.db.fetchall(
            "SELECT slug FROM user_notes WHERE user_id = ? ORDER BY slug ASC",
            (user_id,),
        )
        return [r["slug"] for r in rows]

    def close(self) -> None:
        self.db.close()


class UsageStore:
    """Logs token usage and request counts per user."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS usage_logs (
                id {self.db.auto_id_col},
                user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                mode TEXT NOT NULL DEFAULT 'chat',
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        self.db.ensure_column("usage_logs", "mode", "TEXT NOT NULL DEFAULT 'chat'")

    def log_usage(
        self,
        user_id: str,
        session_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        mode: str = "chat",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        clean_mode = (mode or "chat").strip().lower() or "chat"
        self.db.execute(
            """
            INSERT INTO usage_logs (user_id, session_id, prompt_tokens, completion_tokens, total_tokens, mode, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, session_id, prompt_tokens, completion_tokens, total_tokens, clean_mode, now),
            commit=True,
        )

    def get_daily_counts(self) -> dict[str, int]:
        rows = self.db.fetchall("SELECT created_at FROM usage_logs")
        counts: dict[str, int] = {}
        for r in rows:
            day = str(r.get("created_at", ""))[:10]
            if len(day) == 10:
                counts[day] = counts.get(day, 0) + 1
        return counts

    def get_mode_breakdown(self) -> dict[str, int]:
        rows = self.db.fetchall("SELECT mode, COUNT(*) AS cnt FROM usage_logs GROUP BY mode")
        return {str(r.get("mode") or "chat"): int(r["cnt"]) for r in rows}

    def count_requests_today(self, user_id: str) -> int:
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d") + "%"
        row = self.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM usage_logs WHERE user_id = ? AND created_at LIKE ?",
            (user_id, today_prefix),
        )
        return int(row["cnt"]) if row else 0

    def get_user_summary(self, user_id: str) -> dict[str, int]:
        row = self.db.fetchone(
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
        )
        out = (
            {k: int(v) for k, v in row.items()}
            if row
            else {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        )
        out["requests_today"] = self.count_requests_today(user_id)
        return out

    def close(self) -> None:
        self.db.close()


class ShareStore:
    """Manages public read-only share links for user chat sessions."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS shared_chats (
                share_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL UNIQUE,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )

    def create_or_get_share(self, session_id: str, user_id: str, title: str, topic: str = "") -> dict:
        row = self.db.fetchone(
            "SELECT share_id, session_id, user_id, title, topic, created_at "
            "FROM shared_chats WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )
        if row:
            return row

        share_id = uuid4().hex[:14]
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """
            INSERT INTO shared_chats (share_id, session_id, user_id, title, topic, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (share_id, session_id, user_id, title[:80], topic, now),
            commit=True,
        )
        return {
            "share_id": share_id,
            "session_id": session_id,
            "user_id": user_id,
            "title": title[:80],
            "topic": topic,
            "created_at": now,
        }

    def get_share(self, share_id: str) -> dict | None:
        return self.db.fetchone(
            "SELECT share_id, session_id, user_id, title, topic, created_at "
            "FROM shared_chats WHERE share_id = ?",
            (share_id,),
        )

    def list_shares(self, user_id: str) -> list[dict]:
        return self.db.fetchall(
            "SELECT share_id, session_id, user_id, title, topic, created_at "
            "FROM shared_chats WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def delete_share(self, session_id: str, user_id: str) -> bool:
        rc = self.db.execute(
            "DELETE FROM shared_chats WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
            commit=True,
        )
        return rc > 0

    def close(self) -> None:
        self.db.close()


class GemStore:
    """Stores custom user-created Surya AI Agents (Gems) with reusable instructions and default modes."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_gems (
                gem_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                instructions TEXT NOT NULL,
                default_mode TEXT NOT NULL DEFAULT 'chat',
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )

    def create_gem(
        self,
        user_id: str,
        name: str,
        instructions: str,
        description: str = "",
        default_mode: str = "chat",
    ) -> dict:
        clean_name = (name or "").strip()[:80]
        clean_instr = (instructions or "").strip()[:8000]
        if len(clean_name) < 2:
            raise ValueError("Agent name must be at least 2 characters.")
        if len(clean_instr) < 2:
            raise ValueError("Instructions must be at least 2 characters.")
        clean_mode = (default_mode or "chat").strip().lower()
        if clean_mode not in {"chat", "image", "deep_research", "pdf", "learning"}:
            clean_mode = "chat"
        gem_id = uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        clean_desc = (description or "").strip()[:300]
        self.db.execute(
            """
            INSERT INTO user_gems (gem_id, user_id, name, description, instructions, default_mode, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (gem_id, user_id, clean_name, clean_desc, clean_instr, clean_mode, now),
            commit=True,
        )
        return {
            "gem_id": gem_id,
            "user_id": user_id,
            "name": clean_name,
            "description": clean_desc,
            "instructions": clean_instr,
            "default_mode": clean_mode,
            "created_at": now,
        }

    def list_gems(self, user_id: str) -> list[dict]:
        return self.db.fetchall(
            "SELECT gem_id, name, description, instructions, default_mode, created_at "
            "FROM user_gems WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def get_gem(self, user_id: str, gem_id: str) -> dict | None:
        return self.db.fetchone(
            "SELECT gem_id, name, description, instructions, default_mode, created_at "
            "FROM user_gems WHERE user_id = ? AND gem_id = ?",
            (user_id, gem_id),
        )

    def delete_gem(self, user_id: str, gem_id: str) -> bool:
        rc = self.db.execute(
            "DELETE FROM user_gems WHERE user_id = ? AND gem_id = ?",
            (user_id, gem_id),
            commit=True,
        )
        return rc > 0

    def close(self) -> None:
        self.db.close()


class ProjectStore:
    """Stores user-created chat folders / workspaces (Projects) with optional shared instructions."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_projects (
                project_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )

    def create_project(self, user_id: str, name: str, description: str = "") -> dict:
        clean_name = (name or "").strip()[:60]
        if len(clean_name) < 2:
            raise ValueError("Project name must be at least 2 characters.")
        project_id = uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        clean_desc = (description or "").strip()[:200]
        self.db.execute(
            "INSERT INTO user_projects (project_id, user_id, name, description, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (project_id, user_id, clean_name, clean_desc, now),
            commit=True,
        )
        return {
            "project_id": project_id,
            "user_id": user_id,
            "name": clean_name,
            "description": clean_desc,
            "created_at": now,
        }

    def list_projects(self, user_id: str) -> list[dict]:
        return self.db.fetchall(
            "SELECT project_id, name, description, created_at FROM user_projects "
            "WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def delete_project(self, user_id: str, project_id: str) -> bool:
        if self.db.table_exists("chat_sessions"):
            self.db.execute(
                "UPDATE chat_sessions SET project_id = '' WHERE user_id = ? AND project_id = ?",
                (user_id, project_id),
                commit=True,
            )
        rc = self.db.execute(
            "DELETE FROM user_projects WHERE user_id = ? AND project_id = ?",
            (user_id, project_id),
            commit=True,
        )
        return rc > 0

    def close(self) -> None:
        self.db.close()


class ReminderStore:
    """Stores per-user reminders and daily study goals."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_reminders (
                reminder_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                due_at TEXT NOT NULL DEFAULT '',
                done INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )

    def create_reminder(self, user_id: str, title: str, due_at: str = "") -> dict:
        clean_title = (title or "").strip()[:160]
        if len(clean_title) < 2:
            raise ValueError("Reminder title must be at least 2 characters.")
        rid = uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        clean_due = (due_at or "").strip()[:40]
        self.db.execute(
            "INSERT INTO user_reminders (reminder_id, user_id, title, due_at, done, created_at) "
            "VALUES (?, ?, ?, ?, 0, ?)",
            (rid, user_id, clean_title, clean_due, now),
            commit=True,
        )
        return {
            "reminder_id": rid,
            "user_id": user_id,
            "title": clean_title,
            "due_at": clean_due,
            "done": False,
            "created_at": now,
        }

    def list_reminders(self, user_id: str) -> list[dict]:
        rows = self.db.fetchall(
            "SELECT reminder_id, title, due_at, done, created_at FROM user_reminders "
            "WHERE user_id = ? ORDER BY done ASC, created_at DESC",
            (user_id,),
        )
        for r in rows:
            r["done"] = bool(r.get("done", 0))
        return rows

    def set_done(self, user_id: str, reminder_id: str, done: bool) -> bool:
        rc = self.db.execute(
            "UPDATE user_reminders SET done = ? WHERE user_id = ? AND reminder_id = ?",
            (1 if done else 0, user_id, reminder_id),
            commit=True,
        )
        return rc > 0

    def delete_reminder(self, user_id: str, reminder_id: str) -> bool:
        rc = self.db.execute(
            "DELETE FROM user_reminders WHERE user_id = ? AND reminder_id = ?",
            (user_id, reminder_id),
            commit=True,
        )
        return rc > 0

    def close(self) -> None:
        self.db.close()


class FeedbackStore:
    """Stores thumbs-up / thumbs-down ratings on assistant responses."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS message_feedback (
                id {self.db.auto_id_col},
                session_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                message_index INTEGER NOT NULL,
                rating INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, user_id, message_index)
            )
            """,
            commit=True,
        )

    def set_feedback(self, session_id: str, user_id: str, message_index: int, rating: int) -> None:
        if rating not in (1, -1):
            raise ValueError("Rating must be 1 (thumbs up) or -1 (thumbs down).")
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """
            INSERT INTO message_feedback (session_id, user_id, message_index, rating, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(session_id, user_id, message_index) DO UPDATE SET
                rating = excluded.rating,
                created_at = excluded.created_at
            """,
            (session_id, user_id, message_index, rating, now),
            commit=True,
        )

    def get_session_feedback(self, session_id: str, user_id: str) -> dict[int, int]:
        rows = self.db.fetchall(
            "SELECT message_index, rating FROM message_feedback WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )
        return {int(r["message_index"]): int(r["rating"]) for r in rows}

    def admin_summary(self) -> dict[str, int]:
        row = self.db.fetchone(
            """
            SELECT
                COALESCE(SUM(CASE WHEN rating = 1 THEN 1 ELSE 0 END), 0) AS likes,
                COALESCE(SUM(CASE WHEN rating = -1 THEN 1 ELSE 0 END), 0) AS dislikes
            FROM message_feedback
            """
        )
        return {k: int(v) for k, v in row.items()} if row else {"likes": 0, "dislikes": 0}

    def close(self) -> None:
        self.db.close()


def create_sqlite_checkpointer(db_path: Path, database_url: str = "") -> tuple[Any, Any]:
    """Backward-compatible wrapper returning PostgresSaver or SqliteSaver."""
    return create_checkpointer(db_path=db_path, database_url=database_url)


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


def export_json_backup(db: Database, backups_dir: Path, keep_last: int = 10) -> Path:
    """Create a portable JSON snapshot of Surya AI tables (used for PostgreSQL backups)."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    dest_path = backups_dir / f"surya_backup_{stamp}.json"
    tables = (
        "users",
        "chat_sessions",
        "user_memories",
        "user_notes",
        "user_documents",
        "user_subscriptions",
        "payment_orders",
        "shared_chats",
        "message_feedback",
        "usage_logs",
    )
    payload: dict[str, list[dict]] = {}
    for tbl in tables:
        if db.table_exists(tbl):
            rows = db.fetchall(f"SELECT * FROM {tbl}")
            if tbl == "users":
                for r in rows:
                    r.pop("password_hash", None)
            payload[tbl] = rows
    dest_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    existing = sorted(backups_dir.glob("surya_backup_*.json"), reverse=True)
    for old in existing[keep_last:]:
        old.unlink(missing_ok=True)
    return dest_path
