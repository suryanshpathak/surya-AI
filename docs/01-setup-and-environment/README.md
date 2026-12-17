# Topic 1: Setup, Virtual Environment & API Key

This guide explains how to set up Python, `.venv`, dependencies, and your `.env` secrets safely.

---

## Step 1 — Create and Activate Virtual Environment (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks script activation, run directly with `.\.venv\Scripts\python.exe` instead (no activation required).

## Step 2 — Install Project Dependencies

All required packages are listed in [../../requirements.txt](../../requirements.txt):

```powershell
.\.venv\Scripts\pip.exe install -r requirements.txt
```

Key libraries installed:
- `langchain`, `langchain-core`, `langchain-google-genai`: Gemini LLM & tool wrappers
- `langgraph`, `langgraph-checkpoint-sqlite`: Stateful agent loop & SQLite persistence
- `fastapi`, `uvicorn`: Web server & REST API
- `python-dotenv`: Loads `.env` automatically
- `pytest`: Automated test runner

## Step 3 — Configure `.env`

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set:

```env
GOOGLE_API_KEY=your_real_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
```

> **Security Tip:** Never commit `.env` to Git. Keep secrets in `.env` and share only `.env.example`.

## Step 4 — How Configuration Is Loaded

[../../app/config.py](../../app/config.py) reads `.env` via `load_settings()` and automatically creates:
- `data/` for SQLite persistence (`data/chat_history.db`)
- `data/notes/` for notes saved by the AI's custom note tools

## Next Topic

Proceed to [Topic 2: Gemini LLM & Topic-Focused Prompts](../02-llm-and-topic-prompts/README.md).
