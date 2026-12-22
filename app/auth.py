import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.db import Database
from app.totp import build_otpauth_uri, generate_totp_secret, verify_totp

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def validate_email(email: str) -> str:
    """Normalize and validate an email address."""
    cleaned = email.strip().lower()
    if not _EMAIL_RE.match(cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def validate_password_strength(password: str) -> None:
    """Enforce minimum password security rules."""
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        raise ValueError("Password must include at least one letter and one number.")


def hash_password(password: str) -> str:
    """Hash a password with a random 16-byte salt using scrypt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
        dklen=64,
    )
    return f"scrypt${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored scrypt hash in constant time."""
    try:
        algo, salt_hex, derived_hex = stored_hash.split("$", 2)
        if algo != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(derived_hex)
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=16384,
            r=8,
            p=1,
            dklen=len(expected),
        )
        return hmac.compare_digest(candidate, expected)
    except Exception:
        return False


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_access_token(
    user_id: str,
    email: str,
    secret: str,
    ttl_seconds: int = 86400 * 7,
    token_version: int = 0,
) -> str:
    """Create a signed HMAC-SHA256 bearer/cookie session token."""
    payload = {
        "sub": user_id,
        "email": email,
        "tv": int(token_version),
        "exp": int(time.time()) + ttl_seconds,
    }
    payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64encode(sig)}"


def verify_access_token(token: str, secret: str) -> dict | None:
    """Validate token signature and expiration; return payload or None."""
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        actual_sig = _b64decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        payload = json.loads(_b64decode(payload_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


class DuplicateEmailError(Exception):
    """Raised when attempting to register an already-used email address."""


class EmailNotVerifiedError(Exception):
    """Raised when login is attempted before verifying the account email."""


class TotpRequiredError(Exception):
    """Raised when a user with 2FA enabled attempts to log in without a TOTP code."""
    """Raised when login is attempted before verifying email when required."""


class AccountLockedError(Exception):
    """Raised when an account is temporarily locked due to repeated failed logins."""


class UserStore:
    """PostgreSQL/SQLite-backed user accounts, roles, email verifications, and password resets."""

    def __init__(
        self,
        db_path: Path,
        admin_email: str = "",
        require_email_verification: bool = False,
        database_url: str = "",
    ) -> None:
        self.db_path = db_path
        self.admin_email = admin_email.strip().lower()
        self.require_email_verification = require_email_verification
        self.db = Database(db_path=db_path, database_url=database_url)
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                email_verified INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        self.db.ensure_column("users", "role", "TEXT NOT NULL DEFAULT 'user'")
        self.db.ensure_column("users", "email_verified", "INTEGER NOT NULL DEFAULT 1")
        self.db.ensure_column("users", "token_version", "INTEGER NOT NULL DEFAULT 0")
        self.db.ensure_column("users", "failed_attempts", "INTEGER NOT NULL DEFAULT 0")
        self.db.ensure_column("users", "locked_until", "INTEGER NOT NULL DEFAULT 0")
        self.db.ensure_column("users", "totp_secret", "TEXT NOT NULL DEFAULT ''")
        self.db.ensure_column("users", "totp_enabled", "INTEGER NOT NULL DEFAULT 0")
        self.db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS admin_audit_logs (
                id {self.db.auto_id_col},
                admin_user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                target_id TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS password_resets (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """,
            commit=True,
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS email_verifications (
                email TEXT PRIMARY KEY,
                code_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """,
            commit=True,
        )
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_signups (
                email TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        if self.admin_email:
            self.db.execute(
                "UPDATE users SET role = 'admin' WHERE email = ?",
                (self.admin_email,),
                commit=True,
            )

    def create_user(self, name: str, email: str, password: str) -> dict:
        """Validate and register a new user account."""
        clean_name = name.strip()
        if len(clean_name) < 2:
            raise ValueError("Name must be at least 2 characters long.")
        clean_email = validate_email(email)
        validate_password_strength(password)

        if self.db.fetchone("SELECT 1 AS ok FROM users WHERE email = ?", (clean_email,)):
            raise DuplicateEmailError("An account with this email already exists.")

        user_id = uuid4().hex[:16]
        now = datetime.now(timezone.utc).isoformat()
        pw_hash = hash_password(password)
        role = "admin" if (self.admin_email and clean_email == self.admin_email) else "user"
        verified = 0 if self.require_email_verification else 1

        self.db.execute(
            """
            INSERT INTO users (user_id, name, email, password_hash, role, email_verified, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, clean_name[:60], clean_email, pw_hash, role, verified, now),
            commit=True,
        )
        return {
            "user_id": user_id,
            "name": clean_name[:60],
            "email": clean_email,
            "role": role,
            "email_verified": bool(verified),
            "created_at": now,
        }

    def stage_pending_signup(
        self,
        name: str,
        email: str,
        password: str,
        ttl_seconds: int = 900,
    ) -> tuple[str, str]:
        """Stage a signup in `pending_signups` without registering in `users` until verified."""
        clean_name = name.strip()
        if len(clean_name) < 2:
            raise ValueError("Name must be at least 2 characters long.")
        clean_email = validate_email(email)
        validate_password_strength(password)

        if self.db.fetchone("SELECT 1 AS ok FROM users WHERE email = ?", (clean_email,)):
            raise DuplicateEmailError("An account with this email already exists.")

        code = f"{secrets.randbelow(900000) + 100000}"
        code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        pw_hash = hash_password(password)
        now = datetime.now(timezone.utc).isoformat()
        expires_at = int(time.time()) + ttl_seconds
        self.db.execute(
            """
            INSERT INTO pending_signups (email, name, password_hash, code_hash, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(email) DO UPDATE SET
                name = excluded.name,
                password_hash = excluded.password_hash,
                code_hash = excluded.code_hash,
                expires_at = excluded.expires_at,
                created_at = excluded.created_at
            """,
            (clean_email, clean_name[:60], pw_hash, code_hash, expires_at, now),
            commit=True,
        )
        return clean_email, code

    def create_email_verification(self, email: str, ttl_seconds: int = 900) -> str | None:
        """Create a 6-digit verification code for a pending signup or unverified user."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return None

        code = f"{secrets.randbelow(900000) + 100000}"
        code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        expires_at = int(time.time()) + ttl_seconds

        if self.db.fetchone("SELECT email FROM pending_signups WHERE email = ?", (clean_email,)):
            self.db.execute(
                "UPDATE pending_signups SET code_hash = ?, expires_at = ? WHERE email = ?",
                (code_hash, expires_at, clean_email),
                commit=True,
            )
            return code

        if not self.db.fetchone("SELECT user_id FROM users WHERE email = ?", (clean_email,)):
            return None

        self.db.execute(
            """
            INSERT INTO email_verifications (email, code_hash, expires_at)
            VALUES (?, ?, ?)
            ON CONFLICT(email) DO UPDATE SET code_hash = excluded.code_hash, expires_at = excluded.expires_at
            """,
            (clean_email, code_hash, expires_at),
            commit=True,
        )
        return code

    def verify_email_code(self, email: str, code: str) -> bool:
        """Verify 6-digit code; promotes pending_signups into `users` only upon verification."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return False
        code_hash = hashlib.sha256(code.strip().encode("utf-8")).hexdigest()
        now_ts = int(time.time())

        pending = self.db.fetchone(
            "SELECT email, name, password_hash, code_hash, expires_at, created_at "
            "FROM pending_signups WHERE email = ?",
            (clean_email,),
        )
        if pending:
            if int(pending["expires_at"]) <= now_ts:
                self.db.execute("DELETE FROM pending_signups WHERE email = ?", (clean_email,), commit=True)
                return False
            if not hmac.compare_digest(pending["code_hash"], code_hash):
                return False
            if self.db.fetchone("SELECT 1 AS ok FROM users WHERE email = ?", (clean_email,)):
                self.db.execute("DELETE FROM pending_signups WHERE email = ?", (clean_email,), commit=True)
                return True
            user_id = uuid4().hex[:16]
            now_iso = datetime.now(timezone.utc).isoformat()
            role = "admin" if (self.admin_email and clean_email == self.admin_email) else "user"
            self.db.execute(
                """
                INSERT INTO users (user_id, name, email, password_hash, role, email_verified, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (user_id, pending["name"], clean_email, pending["password_hash"], role, now_iso),
                commit=True,
            )
            self.db.execute("DELETE FROM pending_signups WHERE email = ?", (clean_email,), commit=True)
            return True

        row = self.db.fetchone(
            "SELECT code_hash, expires_at FROM email_verifications WHERE email = ?",
            (clean_email,),
        )
        if not row or int(row["expires_at"]) <= now_ts:
            return False
        if not hmac.compare_digest(row["code_hash"], code_hash):
            return False

        self.db.execute("UPDATE users SET email_verified = 1 WHERE email = ?", (clean_email,), commit=True)
        self.db.execute("DELETE FROM email_verifications WHERE email = ?", (clean_email,), commit=True)
        return True

    def upsert_oauth_user(self, name: str, email: str) -> dict:
        """Find or create a verified user account via Google OAuth."""
        clean_email = validate_email(email)
        clean_name = (name or clean_email.split("@")[0]).strip()[:60]
        row = self.db.fetchone(
            "SELECT user_id, name, email, role, created_at FROM users WHERE email = ?",
            (clean_email,),
        )
        if row:
            self.db.execute("UPDATE users SET email_verified = 1 WHERE user_id = ?", (row["user_id"],), commit=True)
            return {
                "user_id": row["user_id"],
                "name": row["name"],
                "email": row["email"],
                "role": row["role"],
                "email_verified": True,
                "created_at": row["created_at"],
            }

        user_id = uuid4().hex[:16]
        now = datetime.now(timezone.utc).isoformat()
        role = "admin" if (self.admin_email and clean_email == self.admin_email) else "user"
        unusable_pw = hash_password(secrets.token_urlsafe(32))
        self.db.execute(
            """
            INSERT INTO users (user_id, name, email, password_hash, role, email_verified, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (user_id, clean_name, clean_email, unusable_pw, role, now),
            commit=True,
        )
        return {
            "user_id": user_id,
            "name": clean_name,
            "email": clean_email,
            "role": role,
            "email_verified": True,
            "created_at": now,
        }

    def authenticate(self, email: str, password: str, totp_code: str = "") -> dict | None:
        """Verify email, password, and optional TOTP 2FA with brute-force lockout."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return None

        row = self.db.fetchone(
            "SELECT user_id, name, email, password_hash, role, email_verified, created_at, "
            "token_version, failed_attempts, locked_until, totp_secret, totp_enabled FROM users WHERE email = ?",
            (clean_email,),
        )
        if not row:
            return None

        now = int(time.time())
        locked_until = int(row.get("locked_until") or 0)
        if locked_until > now:
            wait_mins = max(1, (locked_until - now + 59) // 60)
            raise AccountLockedError(
                f"Account temporarily locked after multiple failed attempts. Try again in {wait_mins} minute(s)."
            )

        if not verify_password(password, row["password_hash"]):
            attempts = int(row.get("failed_attempts") or 0) + 1
            new_lock = now + 600 if attempts >= 5 else 0
            self.db.execute(
                "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE user_id = ?",
                (0 if new_lock else attempts, new_lock, row["user_id"]),
                commit=True,
            )
            if new_lock:
                raise AccountLockedError(
                    "Account temporarily locked for 10 minutes after 5 failed login attempts."
                )
            return None

        if bool(row.get("totp_enabled")) and row.get("totp_secret"):
            if not (totp_code or "").strip():
                raise TotpRequiredError("Enter the 6-digit code from your authenticator app.")
            if not verify_totp(str(row["totp_secret"]), totp_code):
                attempts = int(row.get("failed_attempts") or 0) + 1
                new_lock = now + 600 if attempts >= 5 else 0
                self.db.execute(
                    "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE user_id = ?",
                    (0 if new_lock else attempts, new_lock, row["user_id"]),
                    commit=True,
                )
                if new_lock:
                    raise AccountLockedError(
                        "Account temporarily locked for 10 minutes after 5 failed attempts."
                    )
                return None

        if int(row.get("failed_attempts") or 0) > 0 or locked_until > 0:
            self.db.execute(
                "UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE user_id = ?",
                (row["user_id"],),
                commit=True,
            )
        if self.require_email_verification and not row["email_verified"]:
            raise EmailNotVerifiedError("Please verify your email address before logging in.")

        return {
            "user_id": row["user_id"],
            "name": row["name"],
            "email": row["email"],
            "role": row["role"],
            "email_verified": bool(row["email_verified"]),
            "totp_enabled": bool(row.get("totp_enabled")),
            "token_version": int(row.get("token_version") or 0),
            "created_at": row["created_at"],
        }

    def get_user_by_id(self, user_id: str) -> dict | None:
        """Look up a public user profile by user_id."""
        row = self.db.fetchone(
            "SELECT user_id, name, email, role, email_verified, totp_enabled, token_version, created_at "
            "FROM users WHERE user_id = ?",
            (user_id,),
        )
        if not row:
            return None
        row["email_verified"] = bool(row["email_verified"])
        row["totp_enabled"] = bool(row.get("totp_enabled"))
        row["token_version"] = int(row.get("token_version") or 0)
        return row

    def begin_totp_setup(self, user_id: str) -> dict:
        """Generate and store a pending TOTP secret for `user_id`."""
        row = self.db.fetchone("SELECT email, totp_enabled FROM users WHERE user_id = ?", (user_id,))
        if not row:
            raise ValueError("User not found.")
        secret = generate_totp_secret()
        self.db.execute(
            "UPDATE users SET totp_secret = ?, totp_enabled = 0 WHERE user_id = ?",
            (secret, user_id),
            commit=True,
        )
        return {
            "secret": secret,
            "otpauth_uri": build_otpauth_uri(secret, row["email"], issuer="Surya AI"),
            "totp_enabled": False,
        }

    def enable_totp(self, user_id: str, code: str) -> bool:
        """Verify the user's 6-digit authenticator code and activate 2FA."""
        row = self.db.fetchone("SELECT totp_secret FROM users WHERE user_id = ?", (user_id,))
        if not row or not row.get("totp_secret"):
            raise ValueError("Start 2FA setup first before enabling.")
        if not verify_totp(str(row["totp_secret"]), code):
            return False
        self.db.execute("UPDATE users SET totp_enabled = 1 WHERE user_id = ?", (user_id,), commit=True)
        return True

    def disable_totp(self, user_id: str, password: str = "", code: str = "") -> bool:
        """Disable 2FA after verifying either the account password or a valid TOTP code."""
        row = self.db.fetchone(
            "SELECT password_hash, totp_secret, totp_enabled FROM users WHERE user_id = ?",
            (user_id,),
        )
        if not row:
            return False
        ok = False
        if password and verify_password(password, row["password_hash"]):
            ok = True
        elif code and row.get("totp_secret") and verify_totp(str(row["totp_secret"]), code):
            ok = True
        if not ok:
            return False
        self.db.execute(
            "UPDATE users SET totp_secret = '', totp_enabled = 0 WHERE user_id = ?",
            (user_id,),
            commit=True,
        )
        return True

    def revoke_all_sessions(self, user_id: str) -> int:
        """Bump token_version to invalidate all previously issued session tokens for user_id."""
        row = self.db.fetchone("SELECT token_version FROM users WHERE user_id = ?", (user_id,))
        next_tv = (int(row.get("token_version") or 0) + 1) if row else 1
        self.db.execute(
            "UPDATE users SET token_version = ? WHERE user_id = ?",
            (next_tv, user_id),
            commit=True,
        )
        return next_tv

    def log_admin_action(self, admin_user_id: str, action: str, target_id: str = "", detail: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO admin_audit_logs (admin_user_id, action, target_id, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (admin_user_id, action[:60], target_id[:80], detail[:300], now),
            commit=True,
        )

    def list_admin_audit_logs(self, limit: int = 50) -> list[dict]:
        safe_limit = max(1, min(int(limit), 200))
        return self.db.fetchall(
            "SELECT id, admin_user_id, action, target_id, detail, created_at "
            "FROM admin_audit_logs ORDER BY id DESC LIMIT ?",
            (safe_limit,),
        )

    def delete_user_account(self, user_id: str) -> bool:
        """Delete a user and all user-scoped records across SQLite/PostgreSQL tables."""
        user_row = self.db.fetchone("SELECT user_id, email FROM users WHERE user_id = ?", (user_id,))
        if not user_row:
            return False
        for tbl in (
            "chat_sessions",
            "user_memories",
            "user_notes",
            "user_documents",
            "document_chunks",
            "generated_files",
            "image_generation_logs",
            "shared_chats",
            "message_feedback",
            "usage_logs",
            "user_gems",
            "user_projects",
            "user_reminders",
            "password_resets",
            "user_subscriptions",
        ):
            if self.db.table_exists(tbl):
                self.db.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (user_id,), commit=True)
        if self.db.table_exists("email_verifications"):
            self.db.execute("DELETE FROM email_verifications WHERE email = ?", (user_row["email"],), commit=True)
        self.db.execute("DELETE FROM users WHERE user_id = ?", (user_id,), commit=True)
        return True

    def list_users(self) -> list[dict]:
        """Return all registered user profiles (without password hashes)."""
        rows = self.db.fetchall(
            "SELECT user_id, name, email, role, email_verified, created_at FROM users ORDER BY created_at DESC"
        )
        for r in rows:
            r["email_verified"] = bool(r["email_verified"])
        return rows

    def set_role(self, user_id: str, role: str) -> bool:
        """Update a user's role ('user' or 'admin')."""
        clean_role = role.strip().lower()
        if clean_role not in {"user", "admin"}:
            raise ValueError("Role must be 'user' or 'admin'.")
        rc = self.db.execute("UPDATE users SET role = ? WHERE user_id = ?", (clean_role, user_id), commit=True)
        return rc > 0

    def create_password_reset(self, email: str, ttl_seconds: int = 900) -> str | None:
        """Generate a short-lived password reset token if the email exists."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return None

        row = self.db.fetchone("SELECT user_id FROM users WHERE email = ?", (clean_email,))
        if not row:
            return None

        raw_token = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        expires_at = int(time.time()) + ttl_seconds
        self.db.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],), commit=True)
        self.db.execute(
            "INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, row["user_id"], expires_at),
            commit=True,
        )
        return raw_token

    def reset_password(self, raw_token: str, new_password: str) -> bool:
        """Validate a reset token and update the user's password hash."""
        validate_password_strength(new_password)
        token_hash = hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()
        row = self.db.fetchone(
            "SELECT user_id, expires_at FROM password_resets WHERE token_hash = ?",
            (token_hash,),
        )
        if not row or int(row["expires_at"]) <= int(time.time()):
            self.db.execute("DELETE FROM password_resets WHERE token_hash = ?", (token_hash,), commit=True)
            return False

        pw_hash = hash_password(new_password)
        self.db.execute(
            "UPDATE users SET password_hash = ?, failed_attempts = 0, locked_until = 0, "
            "token_version = token_version + 1 WHERE user_id = ?",
            (pw_hash, row["user_id"]),
            commit=True,
        )
        self.db.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],), commit=True)
        return True

    def close(self) -> None:
        self.db.close()
