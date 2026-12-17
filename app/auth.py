import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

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
) -> str:
    """Create a signed HMAC-SHA256 bearer/cookie session token."""
    payload = {
        "sub": user_id,
        "email": email,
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
    """Raised when login is attempted before verifying email when required."""


class UserStore:
    """SQLite-backed user accounts, roles, email verifications, and password-reset store."""

    def __init__(
        self,
        db_path: Path,
        admin_email: str = "",
        require_email_verification: bool = False,
    ) -> None:
        self.db_path = db_path
        self.admin_email = admin_email.strip().lower()
        self.require_email_verification = require_email_verification
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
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
            """
        )
        cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(users)").fetchall()}
        if "role" not in cols:
            self._conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
        if "email_verified" not in cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1"
            )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS password_resets (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_verifications (
                email TEXT PRIMARY KEY,
                code_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """
        )
        if self.admin_email:
            self._conn.execute(
                "UPDATE users SET role = 'admin' WHERE email = ?",
                (self.admin_email,),
            )
        self._conn.commit()

    def create_user(self, name: str, email: str, password: str) -> dict:
        """Validate and register a new user account."""
        clean_name = name.strip()
        if len(clean_name) < 2:
            raise ValueError("Name must be at least 2 characters long.")
        clean_email = validate_email(email)
        validate_password_strength(password)

        existing = self._conn.execute(
            "SELECT 1 FROM users WHERE email = ?", (clean_email,)
        ).fetchone()
        if existing:
            raise DuplicateEmailError("An account with this email already exists.")

        user_id = uuid4().hex[:16]
        now = datetime.now(timezone.utc).isoformat()
        pw_hash = hash_password(password)
        role = "admin" if (self.admin_email and clean_email == self.admin_email) else "user"
        verified = 0 if self.require_email_verification else 1

        self._conn.execute(
            """
            INSERT INTO users (user_id, name, email, password_hash, role, email_verified, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, clean_name[:60], clean_email, pw_hash, role, verified, now),
        )
        self._conn.commit()
        return {
            "user_id": user_id,
            "name": clean_name[:60],
            "email": clean_email,
            "role": role,
            "email_verified": bool(verified),
            "created_at": now,
        }

    def create_email_verification(self, email: str, ttl_seconds: int = 900) -> str | None:
        """Create a 6-digit verification code for `email`."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return None
        row = self._conn.execute(
            "SELECT user_id FROM users WHERE email = ?", (clean_email,)
        ).fetchone()
        if not row:
            return None

        code = f"{secrets.randbelow(900000) + 100000}"
        code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        expires_at = int(time.time()) + ttl_seconds
        self._conn.execute(
            """
            INSERT INTO email_verifications (email, code_hash, expires_at)
            VALUES (?, ?, ?)
            ON CONFLICT(email) DO UPDATE SET code_hash = excluded.code_hash, expires_at = excluded.expires_at
            """,
            (clean_email, code_hash, expires_at),
        )
        self._conn.commit()
        return code

    def verify_email_code(self, email: str, code: str) -> bool:
        """Verify 6-digit email verification code and mark account verified."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return False
        code_hash = hashlib.sha256(code.strip().encode("utf-8")).hexdigest()
        row = self._conn.execute(
            "SELECT code_hash, expires_at FROM email_verifications WHERE email = ?",
            (clean_email,),
        ).fetchone()
        if not row or int(row["expires_at"]) <= int(time.time()):
            return False
        if not hmac.compare_digest(row["code_hash"], code_hash):
            return False

        self._conn.execute("UPDATE users SET email_verified = 1 WHERE email = ?", (clean_email,))
        self._conn.execute("DELETE FROM email_verifications WHERE email = ?", (clean_email,))
        self._conn.commit()
        return True

    def upsert_oauth_user(self, name: str, email: str) -> dict:
        """Find or create a verified user account via Google OAuth."""
        clean_email = validate_email(email)
        clean_name = (name or clean_email.split("@")[0]).strip()[:60]
        row = self._conn.execute(
            "SELECT user_id, name, email, role, created_at FROM users WHERE email = ?",
            (clean_email,),
        ).fetchone()
        if row:
            self._conn.execute("UPDATE users SET email_verified = 1 WHERE user_id = ?", (row["user_id"],))
            self._conn.commit()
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
        self._conn.execute(
            """
            INSERT INTO users (user_id, name, email, password_hash, role, email_verified, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (user_id, clean_name, clean_email, unusable_pw, role, now),
        )
        self._conn.commit()
        return {
            "user_id": user_id,
            "name": clean_name,
            "email": clean_email,
            "role": role,
            "email_verified": True,
            "created_at": now,
        }

    def authenticate(self, email: str, password: str) -> dict | None:
        """Verify email and password, returning public user profile or None."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return None

        row = self._conn.execute(
            "SELECT user_id, name, email, password_hash, role, email_verified, created_at "
            "FROM users WHERE email = ?",
            (clean_email,),
        ).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            return None
        if self.require_email_verification and not row["email_verified"]:
            raise EmailNotVerifiedError("Please verify your email address before logging in.")

        return {
            "user_id": row["user_id"],
            "name": row["name"],
            "email": row["email"],
            "role": row["role"],
            "email_verified": bool(row["email_verified"]),
            "created_at": row["created_at"],
        }

    def get_user_by_id(self, user_id: str) -> dict | None:
        """Look up a public user profile by user_id."""
        row = self._conn.execute(
            "SELECT user_id, name, email, role, email_verified, created_at FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["email_verified"] = bool(d["email_verified"])
        return d

    def list_users(self) -> list[dict]:
        """Return all registered user profiles (without password hashes)."""
        rows = self._conn.execute(
            "SELECT user_id, name, email, role, email_verified, created_at FROM users ORDER BY created_at DESC"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["email_verified"] = bool(d["email_verified"])
            out.append(d)
        return out

    def set_role(self, user_id: str, role: str) -> bool:
        """Update a user's role ('user' or 'admin')."""
        clean_role = role.strip().lower()
        if clean_role not in {"user", "admin"}:
            raise ValueError("Role must be 'user' or 'admin'.")
        cur = self._conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (clean_role, user_id))
        self._conn.commit()
        return cur.rowcount > 0

    def create_password_reset(self, email: str, ttl_seconds: int = 900) -> str | None:
        """Generate a short-lived password reset token if the email exists."""
        try:
            clean_email = validate_email(email)
        except ValueError:
            return None

        row = self._conn.execute(
            "SELECT user_id FROM users WHERE email = ?", (clean_email,)
        ).fetchone()
        if not row:
            return None

        raw_token = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        expires_at = int(time.time()) + ttl_seconds
        self._conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],))
        self._conn.execute(
            "INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, row["user_id"], expires_at),
        )
        self._conn.commit()
        return raw_token

    def reset_password(self, raw_token: str, new_password: str) -> bool:
        """Validate a reset token and update the user's password hash."""
        validate_password_strength(new_password)
        token_hash = hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()
        row = self._conn.execute(
            "SELECT user_id, expires_at FROM password_resets WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        if not row or int(row["expires_at"]) <= int(time.time()):
            self._conn.execute("DELETE FROM password_resets WHERE token_hash = ?", (token_hash,))
            self._conn.commit()
            return False

        pw_hash = hash_password(new_password)
        self._conn.execute(
            "UPDATE users SET password_hash = ? WHERE user_id = ?",
            (pw_hash, row["user_id"]),
        )
        self._conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],))
        self._conn.commit()
        return True

    def close(self) -> None:
        self._conn.close()
