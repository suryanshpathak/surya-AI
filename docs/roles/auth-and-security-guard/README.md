# Role: Auth & Security Guard (`app/auth.py`, `app/ratelimit.py`, `app/email_service.py`)

## Core Files
- [../../../app/auth.py](../../../app/auth.py)
- [../../../app/ratelimit.py](../../../app/ratelimit.py)
- [../../../app/email_service.py](../../../app/email_service.py)

## Responsibilities
- **Account & Role Lifecycle**: Enforces email format validation, duplicate-email rejection (`409`), strong passwords (`>= 8` chars with letter + digit), user `role` (`user`/`admin`) with `ADMIN_EMAIL` bootstrap, optional 6-digit email OTP verification (`REQUIRE_EMAIL_VERIFICATION`), and Google OAuth (`upsert_oauth_user()`).
- **Cryptography**: Hashes passwords with per-user 16-byte random salts using `scrypt`, verifies with `hmac.compare_digest`, and signs 7-day `HttpOnly` / Bearer tokens with HMAC-SHA256.
- **SMTP Password Recovery & Verification**: Issues SHA-256 hashed 15-minute password reset tokens (`password_resets`) and 6-digit codes (`email_verifications`) delivered strictly via SMTP (`app/email_service.py`), never leaked in HTTP responses.
- **Abuse, SSRF & Header Protection**: `SlidingWindowLimiter` throttles `/api/auth/login` (`15 req/min`) and `/api/chat*` (`40 req/min`) with `429`; `fetch_webpage` blocks private/loopback/link-local IPs; `server.py` enforces `CSP`, `X-Frame-Options`, `X-Content-Type-Options`, and `Referrer-Policy`.
