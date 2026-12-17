# Topic 6: Integrating Into Your Own Project & Testing

This guide explains how to connect this custom AI backend to any frontend or Python project, and how to run automated tests.

---

## Option A — Integrate via HTTP API (React, Next.js, Mobile, Any Language)

Keep `uvicorn app.server:app` running and call `POST /api/chat` from your frontend or backend:

```javascript
async function askProjectAI(message, sessionId = null, topic = "") {
  const res = await fetch("http://127.0.0.1:8000/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, session_id: sessionId, topic }),
  });
  return await res.json(); // { session_id, topic, reply }
}
```

> **Tip:** Save `session_id` in your client state or `localStorage` so every follow-up message continues the same conversation and topic.
> If your frontend runs on a different port (e.g., `http://localhost:3000`), add FastAPI's `CORSMiddleware` in [../../app/server.py](../../app/server.py).

## Option B — Import Directly in Python

```python
from app.agent import ProjectAgent
from app.config import load_settings

settings = load_settings()
agent = ProjectAgent(settings)

reply1 = agent.chat(session_id="user-42", message="Let's design a login API", topic="Backend")
reply2 = agent.chat(session_id="user-42", message="Which database tables do I need?")
print(reply2)

agent.close()
```

## Step 2 — Run Automated Tests

Run the pytest suite in [../../tests/test_app.py](../../tests/test_app.py):

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

These tests verify:
- Custom tools (`calculate`, `save_note`, `read_note`, `list_notes`)
- Persistent SQLite memory across separate `ProjectAgent` restarts
- FastAPI endpoints (`/`, `/api/health`, `/api/chat`, `/api/sessions`, `DELETE /api/sessions/{id}`)

## Step 3 — Recommended Next Upgrades

1. **Knowledge Base / RAG**: Add a vector store (e.g., Chroma or FAISS) so the AI answers from your project PDFs and docs.
2. **CORS & Auth**: Add `CORSMiddleware` and API key/JWT auth before deploying publicly.
3. **Streaming Responses**: Upgrade `/api/chat` to Server-Sent Events (SSE) for real-time token streaming.
