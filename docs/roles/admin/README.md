# Role: Administrator (`role = "admin"`)

## How Admin Access Is Granted
- Set `ADMIN_EMAIL=you@example.com` in `.env`. On signup or server startup, that user is assigned `role = "admin"` in SQLite (`users.role`).
- Non-admin accounts receive `403 Forbidden` on all `/api/admin/*` endpoints.

## Capabilities
- **Admin Dashboard Modal** (header **Admin** button or sidebar **Admin Dashboard**, visible only to admins):
  - View total users, active paid plans, paid Razorpay orders, INR revenue, and Good/Bad feedback totals (`GET /api/admin/overview`).
  - Switch to the **Users & Roles** tab to update any user's role (`user` / `admin`) or Surya AI plan (`POST /api/admin/users/{user_id}/plan`, `POST /api/admin/users/{user_id}/role`).
  - Switch to the **Razorpay Orders** tab to inspect recent orders and manually sync pending payments (`POST /api/admin/orders/{order_id}/sync`).
  - Click **Backup DB** (`GET /api/admin/backup` / `POST /api/admin/backup`) to generate and download a consistent SQLite WAL snapshot (pruned to the latest 10 backups in `data/backups/`).
