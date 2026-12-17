# Role: Billing & Razorpay Controller (`app/billing.py`, `app/models.py`)

## Core Files
- [../../../app/billing.py](../../../app/billing.py)
- [../../../app/models.py](../../../app/models.py)

## Responsibilities
- **Model Catalog**: Defines original Surya AI tiers (`surya-mini`, `surya-core`, `surya-ultra`), pricing in INR/paise, message limits, context sizes, and vision permissions.
- **Access & Quota Gate**: `check_chat_access()` blocks locked models, blocked vision usage, expired plans, and exhausted free quotas with `UpgradeRequiredError` (`402 Payment Required`).
- **Real Razorpay Order Creation & Sync**: `create_order()` requires `RAZORPAY_KEY_ID` & `RAZORPAY_KEY_SECRET` (returning `503` if unconfigured), calls `https://api.razorpay.com/v1/orders`, and supports `sync_order_status()` (`/api/billing/orders/{order_id}/sync`) to recover interrupted payments.
- **Signature & Webhook Verification**: `verify_razorpay_payment()` and `handle_webhook()` validate Razorpay's HMAC-SHA256 signatures before activating 30-day subscriptions in `user_subscriptions`.
- **Policy Compliance**: Paired with `/policies/terms`, `/policies/privacy`, `/policies/refund`, and `/policies/contact` pages in `app/server.py`.
