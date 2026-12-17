# Role: Memory, Database & RAG Curator (`app/db.py`, `app/memory.py`, `app/rag.py`)

## Core Files
- [../../../app/db.py](../../../app/db.py)
- [../../../app/memory.py](../../../app/memory.py)
- [../../../app/rag.py](../../../app/rag.py)

## Responsibilities
- **Unified PostgreSQL / SQLite Persistence**: `Database` & `create_checkpointer()` store LangGraph checkpoints and all app tables permanently on **PostgreSQL** (`DATABASE_URL` via `psycopg_pool` + `PostgresSaver`) or locally on **SQLite** (WAL mode + `SqliteSaver`).
- **Session, Notes & Collaboration Stores**: `SessionStore` tracks private chat threads, `NoteStore` persists user notes (`user_notes`), `ShareStore` serves read-only snapshots (`/share/{share_id}`), and `FeedbackStore` records Good/Bad ratings (`message_feedback`).
- **Cross-Chat User Memory**: `MemoryStore` stores persistent user facts (`user_memories`) injected into every chat's system prompt.
- **Hybrid Document RAG**: `DocumentStore` extracts text from `.pdf` (`pypdf`), `.docx`, `.xlsx`, and text/code files, chunks with overlap, and ranks results per `user_id` using **128-dim vector embeddings (`sqlite-vec` on SQLite, `BYTEA` cosine similarity on PostgreSQL) + BM25**.
- **Usage & Backups**: `UsageStore` records request/token metrics (`usage_logs`), while `export_json_backup()` and `create_sqlite_backup()` power Admin backups.
