import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx

from app.config import Settings
from app.db import Database
from app.models import SURYA_MODELS, SuryaModelSpec, get_model_spec, plan_allows_model


class UpgradeRequiredError(Exception):
    """Raised when a user hits free-tier limits, plan expiry, or selects a paid model."""

    def __init__(self, message: str, required_plan: str, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.required_plan = required_plan
        self.code = code


class RazorpayNotConfiguredError(Exception):
    """Raised when real Razorpay API keys are not configured in the environment."""


class BillingStore:
    """Manages Surya AI subscriptions, usage quotas, and real Razorpay orders/payments."""

    def __init__(self, settings: Settings, db_path: Path | None = None) -> None:
        self.settings = settings
        path = db_path or settings.db_path
        self.db = Database(db_path=path, database_url=settings.database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_subscriptions (
                user_id TEXT PRIMARY KEY,
                plan_id TEXT NOT NULL,
                tier TEXT NOT NULL,
                expires_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS payment_orders (
                order_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                amount_paise INTEGER NOT NULL,
                currency TEXT NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL,
                payment_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                paid_at TEXT NOT NULL DEFAULT ''
            )
            """,
            commit=True,
        )

    def razorpay_configured(self) -> bool:
        return bool(self.settings.razorpay_key_id and self.settings.razorpay_key_secret)

    def get_subscription(self, user_id: str, is_admin: bool = False) -> dict:
        """Return active subscription state; admins automatically get Surya Ultra Unlimited."""
        if is_admin:
            spec = SURYA_MODELS["surya-ultra"]
            return {
                "plan_id": spec.model_id,
                "display_name": spec.display_name,
                "tier": spec.tier,
                "expires_at": "",
                "is_expired": False,
                "message_limit": 0,
                "daily_image_limit": 0,
            }
        row = self.db.fetchone(
            "SELECT user_id, plan_id, tier, expires_at, updated_at FROM user_subscriptions WHERE user_id = ?",
            (user_id,),
        )
        if not row:
            return {
                "plan_id": "surya-mini",
                "display_name": SURYA_MODELS["surya-mini"].display_name,
                "tier": "free",
                "expires_at": "",
                "is_expired": False,
                "message_limit": self.settings.free_message_limit,
                "daily_image_limit": self.settings.daily_image_limit,
            }

        plan_id = row["plan_id"]
        tier = row["tier"]
        expires_at = row["expires_at"]
        if tier != "free" and expires_at:
            exp_dt = datetime.fromisoformat(expires_at)
            if exp_dt <= datetime.now(timezone.utc):
                return {
                    "plan_id": "surya-mini",
                    "display_name": SURYA_MODELS["surya-mini"].display_name,
                    "tier": "free",
                    "expires_at": expires_at,
                    "is_expired": True,
                    "message_limit": self.settings.free_message_limit,
                    "daily_image_limit": self.settings.daily_image_limit,
                }

        spec = SURYA_MODELS.get(plan_id, SURYA_MODELS["surya-mini"])
        limit = self.settings.free_message_limit if spec.tier == "free" else spec.monthly_message_limit
        img_limit = self.settings.daily_image_limit if spec.tier == "free" else spec.daily_image_limit
        return {
            "plan_id": spec.model_id,
            "display_name": spec.display_name,
            "tier": spec.tier,
            "expires_at": expires_at,
            "is_expired": False,
            "message_limit": limit,
            "daily_image_limit": img_limit,
        }

    def check_chat_access(
        self,
        user_id: str,
        model_id: str | None,
        requests_used: int,
        has_images: bool = False,
        is_admin: bool = False,
    ) -> SuryaModelSpec:
        """Enforce Surya model tier access, vision access, and daily usage quotas."""
        target = get_model_spec(model_id)
        sub = self.get_subscription(user_id, is_admin=is_admin)

        if not plan_allows_model(sub["tier"], target):
            reason = (
                f"Your previous plan expired. Please renew via Razorpay to use {target.display_name}."
                if sub["is_expired"]
                else f"{target.display_name} requires the {target.tier.title()} plan. Upgrade via Razorpay to unlock it."
            )
            raise UpgradeRequiredError(reason, required_plan=target.model_id, code="MODEL_LOCKED")

        if has_images and not target.allow_vision:
            raise UpgradeRequiredError(
                "Image vision requires Surya Core or Surya Ultra. Upgrade via Razorpay to unlock it.",
                required_plan="surya-core",
                code="VISION_LOCKED",
            )

        if sub["message_limit"] > 0 and requests_used >= sub["message_limit"]:
            raise UpgradeRequiredError(
                f"You have reached your daily limit of {sub['message_limit']} messages today. "
                "Your quota resets daily at 00:00 UTC — upgrade via Razorpay for unlimited messages and images.",
                required_plan="surya-core" if sub["tier"] == "free" else "surya-ultra",
                code="QUOTA_EXCEEDED",
            )

        return target

    def create_order(self, user_id: str, user_email: str, user_name: str, plan_id: str) -> dict:
        """Create a real Razorpay order via Razorpay Orders API."""
        spec = get_model_spec(plan_id)
        if spec.price_paise <= 0:
            raise ValueError("Free tier does not require payment.")
        if not self.razorpay_configured():
            raise RazorpayNotConfiguredError(
                "Razorpay is not configured yet. Add RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET in .env."
            )

        now = datetime.now(timezone.utc).isoformat()
        receipt = f"surya_{user_id[:8]}_{uuid4().hex[:8]}"

        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                "https://api.razorpay.com/v1/orders",
                auth=(self.settings.razorpay_key_id, self.settings.razorpay_key_secret),
                json={
                    "amount": spec.price_paise,
                    "currency": "INR",
                    "receipt": receipt,
                    "notes": {
                        "user_id": user_id,
                        "plan_id": spec.model_id,
                        "email": user_email,
                    },
                },
            )
            resp.raise_for_status()
            rzp_order = resp.json()

        order_id = rzp_order["id"]
        self.db.execute(
            """
            INSERT INTO payment_orders (order_id, user_id, plan_id, amount_paise, currency, mode, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (order_id, user_id, spec.model_id, spec.price_paise, "INR", "razorpay", "created", now),
            commit=True,
        )

        return {
            "key_id": self.settings.razorpay_key_id,
            "order_id": order_id,
            "amount": spec.price_paise,
            "currency": "INR",
            "plan_id": spec.model_id,
            "plan_name": spec.display_name,
            "description": f"Upgrade to {spec.display_name} ({spec.duration_days} days)",
            "prefill": {"name": user_name, "email": user_email},
        }

    def activate_plan(self, user_id: str, plan_id: str) -> dict:
        """Activate or update a user's Surya AI plan (used after payment or by admin)."""
        spec = get_model_spec(plan_id)
        now = datetime.now(timezone.utc)
        expires_at = (
            (now + timedelta(days=spec.duration_days)).isoformat()
            if spec.duration_days > 0
            else ""
        )
        self.db.execute(
            """
            INSERT INTO user_subscriptions (user_id, plan_id, tier, expires_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                plan_id = excluded.plan_id,
                tier = excluded.tier,
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (user_id, spec.model_id, spec.tier, expires_at, now.isoformat()),
            commit=True,
        )
        return self.get_subscription(user_id)

    def _mark_order_paid_and_activate(self, order_id: str, user_id: str, plan_id: str, payment_id: str) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "UPDATE payment_orders SET status = 'paid', payment_id = ?, paid_at = ? WHERE order_id = ?",
            (payment_id, now, order_id),
            commit=True,
        )
        return self.activate_plan(user_id, plan_id)

    def get_order_by_id(self, order_id: str) -> dict | None:
        return self.db.fetchone("SELECT * FROM payment_orders WHERE order_id = ?", (order_id,))

    def verify_razorpay_payment(
        self,
        user_id: str,
        order_id: str,
        payment_id: str,
        signature: str,
    ) -> dict:
        """Verify Razorpay HMAC-SHA256 payment signature and activate the upgraded plan."""
        if not self.razorpay_configured():
            raise RazorpayNotConfiguredError("Razorpay keys are not configured.")

        order = self.db.fetchone(
            "SELECT * FROM payment_orders WHERE order_id = ? AND user_id = ?",
            (order_id, user_id),
        )
        if not order:
            raise ValueError("Payment order not found for this account.")
        if order["status"] == "paid":
            return self.get_subscription(user_id)

        expected = hmac.new(
            self.settings.razorpay_key_secret.encode("utf-8"),
            f"{order_id}|{payment_id}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(expected, signature.strip()):
            raise ValueError("Invalid Razorpay payment signature.")

        return self._mark_order_paid_and_activate(order_id, user_id, order["plan_id"], payment_id)

    def sync_order_status(self, user_id: str, order_id: str) -> dict:
        """Fetch payments for `order_id` directly from Razorpay API to recover dropped browser callbacks."""
        if not self.razorpay_configured():
            raise RazorpayNotConfiguredError("Razorpay keys are not configured.")

        order = self.db.fetchone(
            "SELECT * FROM payment_orders WHERE order_id = ? AND user_id = ?",
            (order_id, user_id),
        )
        if not order:
            raise ValueError("Payment order not found for this account.")
        if order["status"] == "paid":
            return {"status": "paid", "subscription": self.get_subscription(user_id)}

        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"https://api.razorpay.com/v1/orders/{order_id}/payments",
                auth=(self.settings.razorpay_key_id, self.settings.razorpay_key_secret),
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])

        for p in items:
            if (
                p.get("status") in {"captured", "authorized"}
                and int(p.get("amount", 0)) == int(order["amount_paise"])
                and p.get("currency") == order["currency"]
            ):
                sub = self._mark_order_paid_and_activate(order_id, user_id, order["plan_id"], p.get("id", ""))
                return {"status": "paid", "subscription": sub}

        return {"status": order["status"], "subscription": self.get_subscription(user_id)}

    def handle_webhook(self, raw_body: bytes, signature: str) -> dict[str, str]:
        """Verify Razorpay X-Razorpay-Signature webhook and activate paid orders."""
        secret = self.settings.razorpay_webhook_secret
        if not secret:
            raise RazorpayNotConfiguredError("RAZORPAY_WEBHOOK_SECRET is not configured.")

        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature.strip()):
            raise ValueError("Invalid Razorpay webhook signature.")

        event = json.loads(raw_body.decode("utf-8"))
        event_type = event.get("event", "")
        if event_type not in {"payment.captured", "order.paid"}:
            return {"status": "ignored", "event": event_type}

        payment_entity = event.get("payload", {}).get("payment", {}).get("entity", {})
        order_entity = event.get("payload", {}).get("order", {}).get("entity", {})
        order_id = payment_entity.get("order_id") or order_entity.get("id") or ""
        payment_id = payment_entity.get("id") or ""
        if not order_id:
            return {"status": "ignored", "event": event_type}

        order = self.db.fetchone("SELECT * FROM payment_orders WHERE order_id = ?", (order_id,))
        if not order:
            return {"status": "order_not_found", "order_id": order_id}

        if order["status"] != "paid":
            self._mark_order_paid_and_activate(order_id, order["user_id"], order["plan_id"], payment_id)
        return {"status": "activated", "order_id": order_id}

    def list_orders(self, user_id: str) -> list[dict]:
        return self.db.fetchall(
            "SELECT order_id, plan_id, amount_paise, currency, mode, status, payment_id, created_at, paid_at "
            "FROM payment_orders WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def get_order_by_id(self, order_id: str) -> dict | None:
        return self.db.fetchone(
            "SELECT order_id, user_id, plan_id, amount_paise, currency, mode, status, payment_id, created_at, paid_at "
            "FROM payment_orders WHERE order_id = ?",
            (order_id,),
        )

    def admin_summary(self) -> dict:
        """Return aggregate billing metrics and recent Razorpay orders for admins."""
        paid_row = self.db.fetchone(
            "SELECT COUNT(*) AS paid_orders, COALESCE(SUM(amount_paise), 0) AS revenue_paise "
            "FROM payment_orders WHERE status = 'paid'"
        )
        active_subs = self.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM user_subscriptions WHERE tier != 'free'"
        )
        orders = self.db.fetchall(
            "SELECT order_id, user_id, plan_id, amount_paise, currency, status, payment_id, created_at, paid_at "
            "FROM payment_orders ORDER BY created_at DESC LIMIT 50"
        )
        return {
            "paid_orders": int(paid_row["paid_orders"]) if paid_row else 0,
            "revenue_inr": int(paid_row["revenue_paise"]) // 100 if paid_row else 0,
            "active_paid_subscriptions": int(active_subs["cnt"]) if active_subs else 0,
            "recent_orders": orders,
        }

    def get_daily_revenue_inr(self) -> dict[str, float]:
        rows = self.db.fetchall(
            "SELECT amount_paise, paid_at, created_at FROM payment_orders WHERE status = 'paid'"
        )
        totals: dict[str, float] = {}
        for r in rows:
            stamp = str(r.get("paid_at") or r.get("created_at") or "")
            day = stamp[:10]
            if len(day) == 10:
                totals[day] = round(totals.get(day, 0.0) + float(r.get("amount_paise") or 0) / 100.0, 2)
        return totals

    def close(self) -> None:
        self.db.close()
