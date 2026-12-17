# Role: Plus & Pro Subscriber (`surya-core` / `surya-ultra`)

## Responsibilities & Capabilities
- Activated for `30` days immediately after Razorpay signature verification (`POST /api/billing/verify-payment`), webhook delivery, or order status sync (`/api/billing/orders/{order_id}/sync`).
- **Plus (`surya-core` — ₹299 / 30 days)**:
  - Unlocks **Surya Mini** + **Surya Core**
  - Up to `500` messages, `30`-message context window, and **multimodal image vision**
- **Pro (`surya-ultra` — ₹799 / 30 days)**:
  - Unlocks **all Surya AI models** (`Surya Mini`, `Surya Core`, `Surya Ultra`)
  - Up to `5,000` messages, `60`-message context window, and **multimodal image vision**
- Full access to **Personas**, hybrid `.pdf` / `.docx` / `.xlsx` knowledge RAG, all 10 tools, **Share** links, **Export `.md`**, and **Good / Bad** feedback.

## Expiry & Renewal
- When `expires_at` passes, `BillingStore.get_subscription()` marks `is_expired = True` and restricts paid models back to `free` until renewed through **Razorpay**.
