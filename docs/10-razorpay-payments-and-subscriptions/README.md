# Topic 10: Real Razorpay Payments & Plan Upgrades

**Surya AI** processes upgrades exclusively through **Razorpay** ([../../app/billing.py](../../app/billing.py)), requiring real Razorpay API keys and cryptographic HMAC-SHA256 verification before unlocking paid models or extended limits.

---

## 1. Configure Razorpay Keys in `.env`

1. Sign in to the **Razorpay Dashboard** (`Account & Settings -> API Keys`) and generate your **Test Mode** or **Live Mode** keys.
2. Add them to `.env`:
   ```env
   RAZORPAY_KEY_ID=rzp_test_your_key_id
   RAZORPAY_KEY_SECRET=your_key_secret
   RAZORPAY_WEBHOOK_SECRET=your_webhook_secret
   ```
3. Restart `uvicorn`. Without valid Razorpay keys, `/api/billing/create-order` returns `503 Service Unavailable`—no unverified or fake upgrades are permitted.

## 2. End-to-End Real Payment Flow

1. **List Plans (`GET /api/billing/plans`)**: Returns Surya AI tiers, active subscription, usage count, and order history.
2. **Create Razorpay Order (`POST /api/billing/create-order`)**:
   - Calls `https://api.razorpay.com/v1/orders` with Basic Auth (`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`), amount in paise (`29900` or `79900`), and `currency: "INR"`.
   - Saves the order in SQLite (`payment_orders`, `status = "created"`).
3. **Razorpay Checkout (`https://checkout.razorpay.com/v1/checkout.js`)**:
   - Frontend opens the official Razorpay Checkout modal supporting UPI, Cards, NetBanking, and Wallets.
4. **Verify Signature (`POST /api/billing/verify-payment`)**:
   - Server computes `HMAC-SHA256(RAZORPAY_KEY_SECRET, f"{razorpay_order_id}|{razorpay_payment_id}")` and verifies via constant-time `hmac.compare_digest`.
   - Marks `payment_orders.status = "paid"` and activates the user's `30`-day plan in `user_subscriptions`.
5. **Webhook Backup (`POST /api/billing/webhook`)**:
   - Verifies Razorpay's `X-Razorpay-Signature` header using `RAZORPAY_WEBHOOK_SECRET` and activates paid orders on `payment.captured` or `order.paid` events even if the user closes their browser mid-redirect.
