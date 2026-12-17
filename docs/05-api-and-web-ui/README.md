# Topic 5: FastAPI Backend & Surya AI 3D Web Chat UI

This guide explains how to launch **Surya AI**, use the 3D animated browser workspace, and call the authenticated REST & SSE API.

---

## Step 1 — Start the Server

From `c:\Users\patha\OneDrive\Desktop\ai-agentic`:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.server:app --reload
```

Open **http://127.0.0.1:8000** in your browser.
Interactive Swagger API docs are available at **http://127.0.0.1:8000/docs**.

## Step 2 — Surya AI Web Workspace Highlights

Implemented in [../../app/static/index.html](../../app/static/index.html):
- **3D Animated Canvas & Surya Core Orb**: Interactive floating particle starfield + wireframe geometry (`#surya-3d-canvas`) and orbital 3D glassmorphic core orb in the welcome stage.
- **Auth-First Entry**: Sign Up, Log In, Google OAuth ("Continue with Google"), optional 6-digit email verification, and Forgot Password reset flow.
- **Smart Chat Workspace**:
  - Real-time SSE streaming with **Stop**, **Regenerate**, and **Edit** prompt controls
  - Model Tier dropdown (**Surya Mini**, **Surya Core**, **Surya Ultra**), **Persona** selector (`Balanced`, `Coder`, `Study Tutor`, `Writer`, `Analyst`), and **Topic Focus** lock
  - Clean Markdown rendering, syntax-styled code blocks with Copy button, and **KaTeX** LaTeX math rendering
  - File & image attachments (vision unlocked on Plus/Pro), Voice Mic input, Speak aloud, **Good / Bad** reply feedback, public **Share** link generator, and **Export `.md`**
  - Toast notifications and keyboard shortcuts (`Ctrl+K` focus search, `Alt+N` new chat)
  - **Knowledge Docs**, **Memory**, **Upgrade Plans** (Razorpay Checkout), and **Admin Dashboard** modals

## Step 3 — Core API Endpoints (`app/server.py`)

| Area | Key Endpoints |
| :--- | :--- |
| **Auth** | `POST /api/auth/signup`, `POST /api/auth/verify-email`, `POST /api/auth/resend-verification`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/forgot-password`, `POST /api/auth/reset-password`, `GET /api/auth/me`, `GET /api/auth/google/login`, `GET /api/auth/google/callback` |
| **Chat & Sessions** | `POST /api/chat`, `POST /api/chat/stream`, `POST /api/chat/regenerate`, `GET /api/sessions`, `GET /api/sessions/{session_id}`, `PATCH /api/sessions/{session_id}`, `DELETE /api/sessions/{session_id}`, `GET /api/sessions/{session_id}/export`, `POST /api/sessions/{session_id}/share`, `GET /share/{share_id}`, `POST /api/feedback` |
| **Knowledge & Memory** | `GET/POST /api/documents`, `DELETE /api/documents/{doc_id}`, `GET/POST /api/memories`, `DELETE /api/memories/{memory_id}`, `GET /api/usage` |
| **Billing (Razorpay)** | `GET /api/billing/plans`, `POST /api/billing/create-order`, `POST /api/billing/verify-payment`, `POST /api/billing/orders/{order_id}/sync`, `POST /api/billing/webhook` |
| **Admin** | `GET /api/admin/overview`, `POST /api/admin/orders/{order_id}/sync`, `POST /api/admin/users/{user_id}/plan`, `POST /api/admin/users/{user_id}/role`, `GET /api/admin/backup` |
| **Policies & Health** | `GET /api/health`, `GET /policies/terms`, `/policies/privacy`, `/policies/refund`, `/policies/contact`, `GET /robots.txt` |

## Next Topic

Proceed to [Topic 6: Integrating Into Your Own Project & Testing](../06-project-integration/README.md) or [Topic 7: Authentication, Password Security & User Isolation](../07-authentication-and-security/README.md).
