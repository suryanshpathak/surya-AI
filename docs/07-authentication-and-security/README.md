# Topic 7: Authentication, Password Security & User Isolation

Every user opening **Surya AI** must **Sign Up first, then Log In** before accessing the chat workspace or API endpoints.

---

## Step 1 — Authentication Rules Enforced

Implemented in [../../app/auth.py](../../app/auth.py) and [../../app/server.py](../../app/server.py):

1. **Email Validation & Uniqueness**:
   - Emails are normalized (`strip().lower()`) and checked against a standard email format.
   - Duplicate registration attempts return `409 Conflict`.
2. **Password Strength Rules**:
   - Minimum `8` characters, with at least **1 letter** and **1 number**.
3. **Salted `scrypt` Password Hashing**:
   - Plaintext passwords are never stored. Each password gets a random 16-byte salt (`secrets.token_bytes(16)`) and is hashed using `hashlib.scrypt` (`n=16384, r=8, p=1`), verified in constant time with `hmac.compare_digest`.
4. **Generic Login Failure Messages**:
   - Wrong email or wrong password both return `401 Invalid email or password.` so attackers cannot enumerate registered emails.
5. **Signed `HttpOnly` Session Cookies + Bearer Tokens**:
   - On login, the server signs a payload (`sub`, `email`, `exp`) using HMAC-SHA256 (`AUTH_SECRET_KEY` from `.env`, or an auto-generated key persisted in `data/.auth_secret`).
   - Browser sessions receive an `HttpOnly`, `SameSite=Lax` cookie (`surya_session`) valid for 7 days; API clients can also use `Authorization: Bearer <token>`.
6. **Per-User Chat Isolation**:
   - Every session in `chat_sessions` stores `user_id`.
   - User B cannot view, continue, or delete User A's chats (`404` / `403`).

---

## Step 2 — Auth Flow in the UI

1. Opening `http://127.0.0.1:8000` calls `GET /api/auth/me`.
2. If unauthenticated (`401`), Surya AI displays the **Sign Up / Log In** screen.
3. Creating an account via **Sign Up** stores the hashed credentials in SQLite and switches to **Log In** with a confirmation message.
4. Logging in sets the `HttpOnly` session cookie and opens the Surya AI chat workspace.
5. Clicking **Log out** calls `POST /api/auth/logout`, clears the cookie, and returns to the login screen.

---

## Step 3 — Auth API Endpoints

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/auth/signup` | Register a new account (`name`, `email`, `password`) |
| `POST` | `/api/auth/login` | Authenticate and receive `surya_session` cookie + `access_token` |
| `POST` | `/api/auth/logout` | Clear session cookie |
| `GET` | `/api/auth/me` | Return the currently authenticated user's profile |
