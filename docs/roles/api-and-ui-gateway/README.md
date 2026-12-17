# Role: FastAPI Gateway & 3D Web Client (`app/server.py`, `app/static/index.html`)

## Core Files
- [../../../app/server.py](../../../app/server.py)
- [../../../app/static/index.html](../../../app/static/index.html)

## Responsibilities
- **API Gateway**: Exposes REST + SSE endpoints (`/api/auth/*`, `/api/billing/*`, `/api/admin/*`, `/api/chat*`, `/api/sessions*`, `/share/*`, `/api/feedback`, `/api/documents*`, `/api/memories*`, `/api/usage`, `/policies/*`), CORS, security headers middleware, and centralized `402` upgrade handling.
- **Auth-First Web UI**: Enforces **Sign Up -> Log In** (plus **Continue with Google** OAuth, optional 6-digit email OTP verification, and SMTP password reset) before mounting the chat workspace.
- **3D Animated Workspace**: Features the 3D background particle/wireframe canvas + orbital Surya Core orb, model & persona selectors, Razorpay Checkout modal, SSE streaming + Stop/Regenerate/Edit, Markdown/KaTeX math rendering, code copy, file & image attachments, Voice Mic, Speak aloud, Good/Bad reply feedback, Share links, `.md` export, toast alerts, and keyboard shortcuts.
