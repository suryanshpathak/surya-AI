# Role: Memory & Document RAG Curator (`app/memory.py`, `app/rag.py`)

## Core Files
- [../../../app/memory.py](../../../app/memory.py)
- [../../../app/rag.py](../../../app/rag.py)

## Responsibilities
- **Thread Persistence**: `create_sqlite_checkpointer()` persists LangGraph checkpoints in `data/chat_history.db` across server restarts.
- **Session Metadata**: `SessionStore` tracks `session_id`, `user_id`, `title`, `topic`, and `updated_at` (supporting search, rename, and deletion).
- **Cross-Chat User Memory**: `MemoryStore` stores persistent user facts (`user_memories`) injected into every new chat's system prompt.
- **Private Document RAG**: `DocumentStore` extracts text from `.pdf` (`pypdf`) and text/code files, chunks with overlap, and ranks results per `user_id` using BM25 scoring.
- **Usage Auditing**: `UsageStore` records per-user request and token counts in `usage_logs`.
