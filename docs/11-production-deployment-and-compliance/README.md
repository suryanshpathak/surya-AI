# Topic 11: Production Deployment, SMTP & Razorpay Live Compliance

This guide covers the production readiness features required before deploying **Surya AI** publicly and enabling Razorpay Live Mode.

---

## 1. Secure Password Reset via SMTP (`app/email_service.py`)
- `POST /api/auth/forgot-password` never returns `reset_token` in the HTTP response.
- Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, and `SMTP_FROM` in `.env` so reset tokens are emailed via STARTTLS.

## 2. Razorpay Live Compliance & Order Recovery
- Built-in compliance policy pages required for Razorpay Live KYC approval:
  - `/policies/terms` (Terms & Conditions)
  - `/policies/privacy` (Privacy Policy)
  - `/policies/refund` (Refund & Cancellation Policy)
  - `/policies/contact` (Contact Us, using `SUPPORT_EMAIL`)
- **Server-to-Server Order Sync (`POST /api/billing/orders/{order_id}/sync`)**: Queries `https://api.razorpay.com/v1/orders/{order_id}/payments` to verify captured payments if a user's browser closed before the checkout callback completed.

## 3. Container & Cloud Deployment (`Dockerfile`, `docker-compose.yml`, `render.yaml`)
Run locally with Docker Compose (mounts `./data` so SQLite & uploads persist):

```powershell
docker compose up -d --build
```

Or deploy directly to Render using [../../render.yaml](../../render.yaml) (`plan: free` with `/api/health` check). Set `DATABASE_URL` in Render's Environment variables (e.g. from Neon or Supabase free PostgreSQL) so all users, chats, notes, memories, uploaded documents, and Razorpay payments persist permanently across restarts and redeploys.

When deploying behind HTTPS, set `COOKIE_SECURE=true`, update `ALLOWED_ORIGINS`, and set `GOOGLE_REDIRECT_URI` to `https://yourdomain.com/api/auth/google/callback` if using Google OAuth.

## 4. SQLite WAL Mode, Backups, Security Headers & CI
- **WAL Mode & Online Backups**: `app/memory.py` enables SQLite `PRAGMA journal_mode=WAL` for concurrent access and provides `create_sqlite_backup()` (`POST/GET /api/admin/backup`).
- **Security Headers**: `app/server.py` sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: strict-origin-when-cross-origin`, plus `/robots.txt`.
- **GitHub Actions CI**: [../../.github/workflows/ci.yml](../../.github/workflows/ci.yml) runs `pytest -v` automatically on every push and pull request.
