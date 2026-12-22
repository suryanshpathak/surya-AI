"""Idempotent migration script: copy local SQLite data/chat_history.db into PostgreSQL DATABASE_URL.

Usage:
    python scripts/migrate_sqlite_to_postgres.py --dry-run
    python scripts/migrate_sqlite_to_postgres.py
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from dotenv import load_dotenv
from app.db import Database, normalize_postgres_url

TABLES = [
    ("users", "user_id"),
    ("user_subscriptions", "user_id"),
    ("payment_orders", "order_id"),
    ("chat_sessions", "session_id"),
    ("user_memories", "memory_id"),
    ("user_notes", None),
    ("user_documents", "doc_id"),
    ("document_chunks", None),
    ("generated_files", "file_id"),
    ("image_generation_logs", None),
    ("shared_chats", "share_id"),
    ("message_feedback", None),
    ("usage_logs", None),
    ("user_gems", "gem_id"),
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate local SQLite DB to PostgreSQL.")
    parser.add_argument("--sqlite", default=str(BASE_DIR / "data" / "chat_history.db"))
    parser.add_argument("--database-url", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    load_dotenv(BASE_DIR / ".env")
    sqlite_path = Path(args.sqlite)
    if not sqlite_path.exists():
        raise SystemExit(f"SQLite DB not found: {sqlite_path}")

    pg_url = normalize_postgres_url(args.database_url or os.getenv("DATABASE_URL", ""))
    if not pg_url.startswith("postgresql://"):
        raise SystemExit("Please set DATABASE_URL in .env or pass --database-url postgresql://...")

    src = sqlite3.connect(str(sqlite_path))
    src.row_factory = sqlite3.Row
    existing_tables = {
        r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    dst = None if args.dry_run else Database(db_path=None, database_url=pg_url)
    try:
        for table, pk in TABLES:
            if table not in existing_tables:
                continue
            rows = [dict(r) for r in src.execute(f"SELECT * FROM {table}").fetchall()]
            print(f"{table}: {len(rows)} row(s)")
            if args.dry_run or not rows:
                continue
            assert dst is not None
            if not dst.table_exists(table):
                print(f"  [skip] target table '{table}' does not exist yet (start app once with DATABASE_URL first)")
                continue

            cols = [c for c in rows[0].keys() if c != "id" and c != "chunk_id"]
            placeholders = ", ".join(["%s"] * len(cols))
            col_list = ", ".join(cols)
            conflict = f" ON CONFLICT ({pk}) DO NOTHING" if pk else " ON CONFLICT DO NOTHING"
            sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}){conflict}"
            copied = 0
            for row in rows:
                vals = tuple(bytes(row[c]) if isinstance(row[c], memoryview) else row[c] for c in cols)
                try:
                    dst.execute(sql, vals, commit=True)
                    copied += 1
                except Exception as exc:
                    print(f"  [warn] {table} row skipped: {exc}")
            print(f"  copied {copied}/{len(rows)}")
    finally:
        src.close()
        if dst is not None:
            dst.close()
    print("Migration finished." if not args.dry_run else "Dry run complete (no writes made).")


if __name__ == "__main__":
    main()
