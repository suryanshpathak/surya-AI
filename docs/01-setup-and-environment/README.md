# Topic 1: Setup, Virtual Environment & Configuration

This guide explains how to set up Python, `.venv`, dependencies, and your `.env` secrets safely for **Surya AI**.

---

## Step 1 — Create and Activate Virtual Environment (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks script activation, run directly with `.\.venv\Scripts\python.exe` instead (no activation required).

## Step 2 — Install Project Dependencies

All core packages are listed in [../../requirements.txt](../../requirements.txt):

```powershell
.\.venv\Scripts\pip.exe install -r requirements.txt
```

Key libraries installed:
- `langchain`, `langchain-core`, `langchain-google-genai`: LLM & tool-calling wrappers
- `langgraph`, `langgraph-checkpoint-sqlite`, `langgraph-checkpoint-postgres`: Stateful agent loop & SQLite / PostgreSQL checkpointers
- `psycopg[binary]`, `psycopg-pool`: PostgreSQL driver & pooled connections (`DATABASE_URL`)
- `fastapi`, `uvicorn`, `python-multipart`: Web server, SSE streaming, REST API & file uploads
- `pypdf`, `beautifulsoup4`, `ddgs`: PDF extraction, webpage parsing & web search
- `python-dotenv`, `pytest`: `.env` loading & automated test runner

## Step 3 — Configure `.env`

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set your core keys (see [../../.env.example](../../.env.example) for all optional settings):

```env
GOOGLE_API_KEY=your_real_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
FREE_MESSAGE_LIMIT=15
```

Optional production & feature variables in `.env.example`:
- **Model engine overrides**: `SURYA_MINI_ENGINE`, `SURYA_CORE_ENGINE`, `SURYA_ULTRA_ENGINE`
- **Permanent PostgreSQL storage**: `DATABASE_URL` (falls back to SQLite `data/chat_history.db` when unset)
- **Razorpay Billing**: `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`
- **Auth, Admin & Google OAuth**: `AUTH_SECRET_KEY`, `ADMIN_EMAIL`, `SUPPORT_EMAIL`, `ALLOWED_ORIGINS`, `COOKIE_SECURE`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`
- **SMTP Email Reset & OTP Verification**: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`, `REQUIRE_EMAIL_VERIFICATION`

> **Security Tip:** Never commit `.env` to Git. Keep secrets in `.env` and share only `.env.example`.

## Step 4 — How Configuration Is Loaded

[../../app/config.py](../../app/config.py) reads `.env` via `load_settings()` and automatically creates:
- `data/` for SQLite persistence (`data/chat_history.db`) and backups
- `data/notes/` and `data/uploads/` for local storage
- `data/.auth_secret` (auto-generated random hex secret if `AUTH_SECRET_KEY` is omitted)

## Next Topic

Proceed to [Topic 2: LLM Engine, Personas & Topic-Focused Prompts](../02-llm-and-topic-prompts/README.md).
