# Topic 9: Original Surya AI Models, Tiers & Long-Time Usage Restrictions

**Surya AI** defines its own original model family in [../../app/models.py](../../app/models.py), completely independent from third-party AI product names in the UI and API.

---

## 1. Available Surya AI Models

| Model ID | Display Name | Tier | Price (30 Days) | Message Limit | Context Window | Vision |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `surya-mini` | **Surya Mini** | `free` | Free | 15 messages (`FREE_MESSAGE_LIMIT`) | 12 messages | No |
| `surya-core` | **Surya Core** | `plus` | ₹299 | 500 messages | 30 messages | Yes |
| `surya-ultra` | **Surya Ultra** | `pro` | ₹799 | 5,000 messages | 60 messages | Yes |

## 2. How Long-Time Usage Restriction & Upgrade Enforcement Works

Implemented in `BillingStore.check_chat_access()` inside [../../app/billing.py](../../app/billing.py):

1. **Free Tier Quota**:
   - Every new user starts on **Surya Mini (`free`)** with `FREE_MESSAGE_LIMIT` (default `15` messages in `.env`).
   - Once `requests_used >= FREE_MESSAGE_LIMIT`, long-time continued usage returns **`402 Payment Required`** (`code: "QUOTA_EXCEEDED"`), prompting the user to upgrade via Razorpay.
2. **Locked Model Protection**:
   - Selecting **Surya Core** or **Surya Ultra** on a Free account returns **`402 Payment Required`** (`code: "MODEL_LOCKED"`), opening the Razorpay upgrade modal immediately.
3. **Vision Gate**:
   - Sending images requires **Surya Core** or **Surya Ultra** (`code: "VISION_LOCKED"`).
4. **Subscription Expiry**:
   - Paid plans last `30` days (`expires_at`). Once expired, `get_subscription()` automatically downgrades access back to `free` until renewed via Razorpay.

## 3. Decoupled Model Engine Configuration

In [../../app/config.py](../../app/config.py), each Surya model maps cleanly to a backend inference engine via `.env` (`SURYA_MINI_ENGINE`, `SURYA_CORE_ENGINE`, `SURYA_ULTRA_ENGINE`) so you can swap underlying engines anytime without changing the UI or client API.
