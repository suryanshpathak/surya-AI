# Topic 7: Authentication, Security, Roles & User Isolation

Every visitor to **Surya AI** must **Sign Up first, then Log In** (or use **Continue with Google**) before accessing chat, billing, documents, or memories.

---

## Step 1 — Password Security & Session Tokens (`app/auth.py`)

Implemented in [../../app/auth.py](../../app/auth.py):
- **Signup Validation**: Validates email format, blocks duplicate registrations (`409 Conflict`), and enforces strong passwords (`>= 8` characters with at least one letter and one digit).
- **Salted `scrypt` Hashing**: Passwords are hashed with unique 16-byte random salts (`scrypt`) and verified using constant-time `hmac.compare_digest`.
- **Signed Tokens & `HttpOnly` Cookies**: Sessions last 7 days via HMAC-SHA256 tokens stored in an `HttpOnly` `surya_session` cookie (and returned as `access_token` for Bearer clients), with `COOKIE_SECURE=true` support for HTTPS.
- **Admin Bootstrap & Roles**: Every account carries a `role` (`user` or `admin`). Any user matching `ADMIN_EMAIL` in `.env` is promoted to `admin` automatically.
- **Strict User Isolation**: Chats, knowledge documents, notes, memories, and subscriptions are always filtered by `user_id` (`403 Forbidden` / `404` for unauthorized access).

## Step 2 — Email Verification, Password Reset & Google OAuth

- **Optional Email OTP Verification**: Set `REQUIRE_EMAIL_VERIFICATION=true` with SMTP settings to require a 6-digit verification code (`POST /api/auth/verify-email` and `/api/auth/resend-verification`) before login.
- **SMTP Password Reset**: `POST /api/auth/forgot-password` generates a 15-minute SHA-256 hashed reset token (`password_resets` table) and sends it via [../../app/email_service.py](../../app/email_service.py) without exposing reset tokens in HTTP responses; `POST /api/auth/reset-password` applies the new password.
- **Google OAuth 2.0**: When `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI` are set, `GET /api/auth/google/login` and `/api/auth/google/callback` allow passwordless sign-in via `upsert_oauth_user()`.

## Step 3 — Rate Limiting, SSRF Guards & Security Headers

- **`SlidingWindowLimiter` ([../../app/ratelimit.py](../../app/ratelimit.py))**: Throttles brute-force login attempts (`15 req/min`) and chat abuse (`40 req/min`) with `429 Too Many Requests`.
- **SSRF Protection ([../../app/tools.py](../../app/tools.py))**: `fetch_webpage` resolves target hosts and blocks `localhost`, private, loopback, and link-local IP ranges.
- **Security Headers Middleware ([../../app/server.py](../../app/server.py))**: Sets `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and `Content-Security-Policy` headers on every response.

## Next Topic

Proceed to [Topic 8: Streaming, Hybrid RAG, Vision & UX Features](../08-rag-streaming-and-advanced-tools/README.md).
