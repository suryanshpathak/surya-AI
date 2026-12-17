# Topic 3: Persistent Chat & Database Storage (PostgreSQL / SQLite)

Unlike basic chatbots that forget everything on restart, **Surya AI** supports **permanent cloud PostgreSQL persistence** (via `DATABASE_URL` on Supabase / Neon / Render) with automatic **local SQLite WAL mode** fallback (`data/chat_history.db`).

---

## Step 1 — Unified Database Layer (`app/db.py`)

Implemented in [../../app/db.py](../../app/db.py):
- **`Database` wrapper**: Automatically chooses PostgreSQL (`psycopg_pool.ConnectionPool`, `max_size=5`) when `DATABASE_URL` is configured, or SQLite (`WAL` mode + `NORMAL` sync) locally, normalizing `?sslmode=require` and translating `?` placeholders transparently.
- **`create_checkpointer(db)`**: Creates LangGraph's `PostgresSaver` (pooled `max_size=3`, calling `.setup()`) on PostgreSQL or `SqliteSaver` on SQLite so full `AgentState` (`messages`, `system_prompt`, `model_id`) survives server restarts and redeploys.

## Step 2 — Modular Persistence Stores (`app/memory.py`)

[../../app/memory.py](../../app/memory.py) manages six domain stores using the shared `Database`:

| Store | Table | Responsibility |
| :--- | :--- | :--- |
| `SessionStore` | `chat_sessions` | Stores `session_id`, `user_id`, `title`, `topic`, `updated_at`; supports create, search, rename, and deletion |
| `MemoryStore` | `user_memories` | Stores cross-chat personal facts per user for system prompt injection |
| `NoteStore` | `user_notes` | Stores user-scoped saved notes created by the agent's note tools |
| `UsageStore` | `usage_logs` | Tracks per-user requests, model usage, and token statistics |
| `ShareStore` | `shared_chats` | Generates public read-only snapshot links (`/share/{share_id}`) |
| `FeedbackStore` | `message_feedback` | Saves user `up` / `down` ratings (`Good` / `Bad`) per reply |

## Step 3 — Thread Lifecycle & Database Backups

- Passing the same `session_id` continues that conversation thread in LangGraph; calling `SessionStore.delete_session(session_id, user_id)` deletes both session metadata and LangGraph checkpoints.
- `rewind_last_turn()` supports editing a previous prompt or regenerating the last assistant reply cleanly in the active checkpoint.
- Backups are supported via `export_json_backup(db)` (works for both PostgreSQL and SQLite, downloadable from the **Admin Dashboard**) and `create_sqlite_backup()` (`data/backups/`).

## Next Topic

Proceed to [Topic 4: Custom Tools & LangGraph Agent Loop](../04-custom-tools-and-agent/README.md).
