# Topic 8: Streaming, RAG, Web Search, Vision & Observability

This guide covers all advanced **Surya AI** capabilities integrated into the project.

---

## 1. Real-Time SSE Streaming & Stop / Regenerate / Edit

- Endpoint: `POST /api/chat/stream` in [../../app/server.py](../../app/server.py)
- Agent method: `ProjectAgent.stream_chat()` in [../../app/agent.py](../../app/agent.py)
- Streams JSON events over `text/event-stream`:
  - `{"type": "status", "text": "Using tool: ..."}` while a tool runs
  - `{"type": "delta", "text": "..."}` as tokens arrive
  - `{"type": "done", "session_id": "...", "reply": "...", "usage": {...}}`
- UI supports **Stop** (`AbortController`), **Regenerate** (`POST /api/sessions/{id}/regenerate` or `rewind_last: true`), and **Edit & resend**.

## 2. Document Knowledge Base (RAG) & Multimodal Vision

- Implemented in [../../app/rag.py](../../app/rag.py) (`DocumentStore`).
- Upload `.pdf`, `.txt`, `.md`, `.py`, `.json`, `.csv`, `.log` via **+ Doc** or **Knowledge Docs** (`POST /api/documents`).
- Files are chunked and indexed privately per `user_id` in SQLite (`user_documents` and `document_chunks`) and queried automatically by the `search_my_documents` tool.
- Attach PNG/JPEG/WEBP/GIF images via **+ Img** (`images` payload in `/api/chat` and `/api/chat/stream`) for multimodal vision analysis.

## 3. Live Web Search, Webpage Reader & Isolated Python Runner

Defined in [../../app/tools.py](../../app/tools.py):
- `web_search(query)`: Searches the web via DuckDuckGo (`ddgs`).
- `fetch_webpage(url)`: Extracts readable page text using `httpx` + `BeautifulSoup` with SSRF protection (blocks `localhost`, private, loopback, and link-local IPs).
- `run_python_code(code)`: Executes short Python snippets in isolated subprocess mode (`python -I`, 5s timeout).
- `save_note`, `read_note`, `list_notes`: Scoped per `user_id` via `contextvars` inside `data/notes/<user_id>/`.

## 4. Long-Term Cross-Chat Memory & Context Window Trimming

- `MemoryStore` in [../../app/memory.py](../../app/memory.py) persists facts across *all* chats (`user_memories` table).
- Manage memories in the **Memory & Usage** modal (`/api/memories`) or let Surya AI save them automatically with `remember_user_fact`.
- `_trim_messages()` in [../../app/agent.py](../../app/agent.py) keeps the last `max_recent_messages` cleanly aligned at a `HumanMessage` boundary.

## 5. Rate Limiting, Usage Tracking & Chat Management

- `SlidingWindowLimiter` in [../../app/ratelimit.py](../../app/ratelimit.py) protects `/api/auth/login` (`15/min`) and `/api/chat*` (`40/min`) with `429 Too Many Requests`.
- `UsageStore` logs request counts and token totals per user (`GET /api/usage`).
- Sidebar supports **Search** (`GET /api/sessions?q=`), **Rename** (`PATCH /api/sessions/{id}`), and **Export `.md`** (`GET /api/sessions/{id}/export`).
