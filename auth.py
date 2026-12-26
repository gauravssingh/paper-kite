"""Simple single-password session auth for self-hosted paper-kite.

Used when `PAPER_AUTH_MODE=password`. Requires only standard-library modules
and a single `PAPER_PASSWORD` environment variable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from http.cookies import SimpleCookie
from typing import Any

SESSION_COOKIE = "paper_kite_pw_session"
DEFAULT_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def parse_cookies(header: str | None) -> dict[str, str]:
    if not header:
        return {}
    jar = SimpleCookie()
    try:
        jar.load(header)
    except Exception:
        return {}
    return {k: m.value for k, m in jar.items()}


def format_cookie(name: str, value: str, *, max_age: int, secure: bool = False) -> str:
    parts = [f"{name}={value}", "Path=/", f"Max-Age={int(max_age)}", "SameSite=Lax", "HttpOnly"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


class PasswordAuthService:
    """Stateless HMAC-signed session auth backed by a single username + password."""

    def __init__(
        self,
        password: str,
        secret: str | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        username: str = "Trader",
    ) -> None:
        self._salt = secrets.token_bytes(16)
        self._pw_hash = self._hash(password, self._salt) if password else b""
        self.configured = bool(password)
        self.username = (username or "Trader").strip() or "Trader"
        raw_secret = (secret or os.environ.get("PAPER_SESSION_SECRET", "")).strip()
        self._secret = raw_secret.encode("utf-8") if raw_secret else secrets.token_bytes(32)
        self.ttl_seconds = max(300, int(ttl_seconds))

    @staticmethod
    def _hash(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)

    def verify_password(self, candidate: str) -> bool:
        if not self.configured or not candidate:
            return False
        derived = self._hash(candidate, self._salt)
        return hmac.compare_digest(derived, self._pw_hash)

    def _sign(self, payload_b64: str) -> str:
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return _b64e(sig)

    def create_session_cookie(self, username: str = "Trader") -> tuple[str, int]:
        now = int(time.time())
        exp = now + self.ttl_seconds
        payload = {"name": username, "iat": now, "exp": exp, "mode": "password"}
        payload_b64 = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        return f"{payload_b64}.{self._sign(payload_b64)}", self.ttl_seconds

    def verify_session_cookie(self, cookie_value: str | None) -> dict[str, Any] | None:
        if not cookie_value or "." not in cookie_value:
            return None
        payload_b64, sig = cookie_value.split(".", 1)
        expected = self._sign(payload_b64)
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            data = json.loads(_b64d(payload_b64).decode("utf-8"))
        except Exception:
            return None
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
