"""Pure-stdlib RFC 6238 TOTP (Two-Factor Authentication) helper for Surya AI."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote


def generate_totp_secret(n_bytes: int = 20) -> str:
    """Generate a random base32-encoded TOTP secret (compatible with Google Authenticator / Authy)."""
    return base64.b32encode(secrets.token_bytes(n_bytes)).decode("ascii").rstrip("=")


def _decode_base32(secret: str) -> bytes:
    cleaned = secret.strip().replace(" ", "").upper()
    padding = "=" * (-len(cleaned) % 8)
    return base64.b32decode(cleaned + padding, casefold=True)


def compute_totp(secret: str, timestamp: float | None = None, step: int = 30, digits: int = 6) -> str:
    """Compute the 6-digit TOTP code for the given secret and Unix timestamp."""
    key = _decode_base32(secret)
    counter = int((time.time() if timestamp is None else timestamp) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)


def verify_totp(
    secret: str,
    code: str,
    window: int = 1,
    step: int = 30,
    digits: int = 6,
    timestamp: float | None = None,
) -> bool:
    """Verify a TOTP code in constant time within ±`window` time steps."""
    cleaned = "".join(ch for ch in (code or "") if ch.isdigit())
    if not secret or len(cleaned) != digits:
        return False
    now = time.time() if timestamp is None else timestamp
    try:
        for offset in range(-window, window + 1):
            candidate = compute_totp(secret, timestamp=now + (offset * step), step=step, digits=digits)
            if hmac.compare_digest(candidate, cleaned):
                return True
    except Exception:
        return False
    return False


def build_otpauth_uri(secret: str, account_email: str, issuer: str = "Surya AI") -> str:
    """Build a standard otpauth:// URI for authenticator apps."""
    label = f"{quote(issuer)}:{quote(account_email)}"
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"
