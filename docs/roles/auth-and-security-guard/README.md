# Role: Auth & Security Guard (`app/auth.py`, `app/ratelimit.py`)

## Core Files
- [../../../app/auth.py](../../../app/auth.py)
- [../../../app/ratelimit.py](../../../app/ratelimit.py)

## Responsibilities
- **Account Lifecycle**: Enforces email format validation, duplicate-email rejection (`409`), and strong passwords (`>= 8` chars with letter + digit).
- **Cryptography**: Hashes passwords with per-user 16-byte random salts using `scrypt`, verifies with `hmac.compare_digest`, and signs 7-day `HttpOnly` / Bearer tokens with HMAC-SHA256.
- **Password Recovery**: Issues SHA-256 hashed 15-minute password reset tokens (`password_resets` table).
- **Brute-Force & Abuse Protection**: `SlidingWindowLimiter` throttles `/api/auth/login` (`15 req/min`) and `/api/chat*` (`40 req/min`) with `429 Too Many Requests`.
- **SSRF Protection**: `app/tools.py` rejects `localhost`, private, loopback, and link-local IPs in `fetch_webpage`.
