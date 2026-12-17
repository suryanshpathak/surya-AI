# Topic 8: Streaming, Hybrid RAG, Vision & UX Features

This guide covers Surya AI's real-time streaming experience, hybrid vector + BM25 document knowledge base, multimodal vision, and interactive workspace capabilities.

---

## 1. Real-Time Token Streaming (SSE)
- Endpoint: `POST /api/chat/stream` in [../../app/server.py](../../app/server.py).
- `ProjectAgent.stream_chat()` emits live SSE events:
  - `meta`: creates/binds `session_id` and returns model metadata
  - `status`: live tool activity updates (`Searching knowledge base...`, `Searching the web...`, etc.)
  - `token`: incremental assistant response chunks
  - `done` / `error`: completion or structured `402` upgrade signal
- UI supports **Stop** mid-stream, **Regenerate** (`POST /api/chat/regenerate`), and **Edit & Resend**.

## 2. Hybrid Document Knowledge Base (RAG) & Multimodal Vision
- Implemented in [../../app/rag.py](../../app/rag.py) (`DocumentStore`).
- Upload `.pdf`, `.docx`, `.xlsx`, `.txt`, `.md`, `.py`, `.json`, `.csv`, and `.log` files (up to `10 MB`) via **+ Doc** or **Knowledge Docs** (`POST /api/documents`).
- PDFs use `pypdf`, `.docx` and `.xlsx` extract structured text natively with Python XML parsing, and chunks are indexed per `user_id` with **128-dim L2-normalized vectors + BM25 hybrid ranking** (`sqlite-vec` on SQLite, `BYTEA` cosine similarity on PostgreSQL).
- Attach images (`PNG`, `JPG`, `WEBP`, `GIF`) using **+ Image** to send multimodal prompts on **Surya Core** (`plus`) and **Surya Ultra** (`pro`).

## 3. Built-In Tools & Cross-Chat Memory
- `search_my_documents`, `web_search`, `fetch_webpage`, `run_python_code`, `calculate`, `get_current_datetime`, `remember_user_fact`, `save_note`, `read_note`, and `list_notes` ([../../app/tools.py](../../app/tools.py)).
- Notes and memories are stored per `user_id` in the database (`user_notes` and `user_memories` tables), and saved memories are managed in the **Memory** modal (`/api/memories`).

## 4. UX, Collaboration & Feedback Polish
- **3D Glassmorphic UI & KaTeX**: Interactive 3D orbital canvas, Personas dropdown, and KaTeX LaTeX math rendering alongside clean Markdown.
- **Voice, Export, Share & Feedback**: Browser **Voice Mic**, **Speak aloud**, `.md` download (`GET /api/sessions/{id}/export`), public read-only share snapshots (`POST /api/sessions/{id}/share` -> `/share/{share_id}`), and **Good / Bad** reply feedback (`POST /api/feedback`).

## Next Topic

Proceed to [Topic 9: Surya AI Original Models, Plans & Quota Gates](../09-surya-models-and-tiers/README.md).
