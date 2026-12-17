# Role: FastAPI Gateway & Web Client (`app/server.py`, `app/static/index.html`)

## Core Files
- [../../../app/server.py](../../../app/server.py)
- [../../../app/static/index.html](../../../app/static/index.html)

## Responsibilities
- **API Gateway**: Exposes REST + SSE endpoints (`/api/auth/*`, `/api/billing/*`, `/api/chat*`, `/api/sessions*`, `/api/documents*`, `/api/memories*`, `/api/usage`), CORS middleware, and centralized `402` upgrade handling.
- **Auth-First Web UI**: Enforces **Sign Up -> Log In** before mounting the chat workspace, with password reset support.
- **Modern Chat Workspace**: Provides the Surya AI model selector, live quota badge, Razorpay Checkout modal, streaming responses + Stop/Regenerate/Edit, Markdown/tables/code copy, file & image attachments, Voice Mic, Speak aloud, and `.md` chat export.
