# Role: Free Subscriber (`surya-mini`)

## Responsibilities & Capabilities
- Must **Sign Up** first, then **Log In** (or use **Continue with Google**) before opening Surya AI.
- Can chat with **Surya Mini** up to `FREE_MESSAGE_LIMIT` (default `15` messages; remaining message counts stay hidden from the UI while limits are enforced by the backend).
- Can choose any **Persona** (`Balanced`, `Coder`, `Study Tutor`, `Writer`, `Analyst`), create/rename/search/share/export (`.md`) and delete their own private chats, and submit **Good / Bad** reply feedback.
- Can upload private knowledge documents (`.pdf`, `.docx`, `.xlsx`, `.txt`, `.md`, `.py`, `.json`, `.csv`, `.log`) and use built-in tools (web search, notes, calculator, Python runner, datetime, cross-chat memory).

## Restrictions
- Cannot access **Surya Core** or **Surya Ultra**.
- Cannot attach images for multimodal vision.
- After reaching `FREE_MESSAGE_LIMIT` messages, further chat requests return `402 Payment Required` and prompt an upgrade via **Razorpay**.

## Upgrade Path
- Click **Upgrade** in the sidebar or select **Surya Core / Surya Ultra** in the header dropdown to pay via **Razorpay** ([Razorpay Guide](../../10-razorpay-payments-and-subscriptions/README.md)).
