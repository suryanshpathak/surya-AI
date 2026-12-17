# Topic 5: FastAPI Backend & Surya AI Web Chat UI

This guide explains how to launch **Surya AI**, use the Gemini/ChatGPT-style browser UI, and call the authenticated REST API.

---

## Step 1 — Start the Server

From `c:\Users\patha\OneDrive\Desktop\ai-agentic`:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.server:app --reload
```

Open **http://127.0.0.1:8000** in your browser.
Interactive Swagger API docs are also available at **http://127.0.0.1:8000/docs**.

## Step 2 — Using the Surya AI Web UI

Implemented in [../../app/static/index.html](../../app/static/index.html):
- **Sign Up -> Log In**: First-time visitors create an account, then log in to unlock the chat workspace.
- **+ New chat**: Starts a new isolated conversation thread.
- **Topic Focus**: Optional top-bar field to lock Surya AI onto one subject.
- **Markdown + Copy Code**: Assistant replies render headings, lists, inline code, and code blocks with a Copy button.
- **Sidebar & User Profile**: Switch or delete your own saved chats and log out anytime.

## Step 3 — Authenticated API Endpoints

Implemented in [../../app/server.py](../../app/server.py):

| Method | Endpoint | Auth Required | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/` | No (UI handles auth) | Serves the Surya AI web app |
| `GET` | `/api/health` | No | Checks server status and model name |
| `POST` | `/api/auth/signup` | No | Registers a new user account |
| `POST` | `/api/auth/login` | No | Logs in, sets `surya_session` cookie, returns `access_token` |
| `POST` | `/api/auth/logout` | No | Clears the session cookie |
| `GET` | `/api/auth/me` | Yes | Returns the logged-in user's profile |
| `POST` | `/api/chat` | Yes | Sends a message (`message`, optional `session_id`, optional `topic`) |
| `GET` | `/api/sessions` | Yes | Lists only the logged-in user's chat sessions |
| `GET` | `/api/sessions/{session_id}` | Yes | Returns message history if owned by the user |
| `DELETE` | `/api/sessions/{session_id}` | Yes | Deletes a session if owned by the user |

### Example Authenticated API Flow (PowerShell)

```powershell
# 1. Sign up
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/auth/signup" -Method Post -ContentType "application/json" `
  -Body '{"name":"Surya User","email":"surya@example.com","password":"Password123"}'

# 2. Log in and grab the Bearer token
$login = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/auth/login" -Method Post -ContentType "application/json" `
  -Body '{"email":"surya@example.com","password":"Password123"}'

# 3. Chat with Surya AI
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/chat" -Method Post -ContentType "application/json" `
  -Headers @{ Authorization = "Bearer $($login.access_token)" } `
  -Body '{"message":"Hi Surya AI, introduce yourself!"}'
```

## Next Topic

Proceed to [Topic 6: Integrating Into Your Own Project & Testing](../06-project-integration/README.md) or [Topic 7: Authentication, Password Security & User Isolation](../07-authentication-and-security/README.md).
