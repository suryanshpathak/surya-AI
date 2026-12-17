# Topic 6: Integrating Into Your Own Project & Testing

This guide explains how to connect the **Surya AI** backend to external apps or Python scripts, and how to run the automated test suite.

---

## Option A — Integrate via Authenticated HTTP API

Keep `uvicorn app.server:app` running (or deploy on Render/Docker), log in to obtain a Bearer `access_token`, and call `POST /api/chat` or `POST /api/chat/stream`:

```javascript
async function askSuryaAI(token, message, sessionId = null, topic = "", modelId = "surya-mini") {
  const res = await fetch("http://127.0.0.1:8000/api/chat", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Authorization": `Bearer ${token}`
    },
    body: JSON.stringify({ message, session_id: sessionId, topic, model_id: modelId }),
  });
  return await res.json(); // { session_id, topic, model_id, model_name, reply }
}
```

> **Tip:** Save `session_id` in client state so follow-up messages continue the same thread. Configure `ALLOWED_ORIGINS` in `.env` when serving your frontend from another origin.

## Option B — Import Directly in Python

```python
from app.agent import ProjectAgent
from app.config import load_settings
from app.db import Database

settings = load_settings()
db = Database(settings.db_path, settings.database_url)
agent = ProjectAgent(settings, db=db)

reply1 = agent.chat(session_id="user-42", message="Let's design a login API", topic="Backend")
reply2 = agent.chat(session_id="user-42", message="Which database tables do I need?")
print(reply2)

agent.close()
db.close()
```

## Step 2 — Run Automated Tests

Run the pytest suite in [../../tests/test_app.py](../../tests/test_app.py):

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

These tests verify:
- Custom tools (`calculate`, `save_note`, `read_note`, `list_notes`, `run_python_code`) and `UserStore` / `BillingStore` / `Database`
- Persistent checkpointer memory across separate `ProjectAgent` restarts
- User signup/login isolation (`401`/`403`), Razorpay order & payment signature verification, subscription enforcement (`402`), admin overview access, password reset flow, policy pages, and feedback/share endpoints

## Step 3 — Production Enhancements Already Included

All core production capabilities are built into the project:
- **Hybrid RAG**: Upload `.pdf`, `.docx`, `.xlsx`, and code/text documents ([Topic 8](../08-rag-streaming-and-advanced-tools/README.md))
- **SSE Streaming & 3D Web UI**: Live tool activity, KaTeX math, Personas, and Share/Feedback ([Topic 5](../05-api-and-web-ui/README.md))
- **Real Razorpay Subscriptions & Admin Controls**: [Topic 9](../09-surya-models-and-tiers/README.md) & [Topic 10](../10-razorpay-payments-and-subscriptions/README.md)
- **PostgreSQL Persistence, CI & Render Deployment**: [Topic 11](../11-production-deployment-and-compliance/README.md)
