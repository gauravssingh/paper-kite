"""OpenID Connect (Pocket ID) client and session helpers for paper-kite.

Implements Authorization Code + PKCE (``S256``) + ``nonce`` + HMAC-signed
transaction cookie (``paper_kite_oidc_tx``) and stateless HMAC-signed session
cookie (``paper_kite_session``) with JWKS signature verification via PyJWT.
Discovery metadata and JWKS are cached in-memory and refreshed automatically
when encountering an unknown ``kid``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import jwt
import requests

logger = logging.getLogger("paper_kite.oidc")

OIDC_TRANSACTION_COOKIE = "paper_kite_oidc_tx"
OIDC_SESSION_COOKIE = "paper_kite_session"
OIDC_TRANSACTION_TTL_SECONDS = 600
DEFAULT_SESSION_TTL_SECONDS = 2592000
DEFAULT_ENV_FILE = Path.home() / ".config" / "paper-kite" / "oidc.env"

_DISCOVERY_CACHE_TTL_SECONDS = 3600
_JWKS_CACHE_TTL_SECONDS = 3600
_SUPPORTED_ID_TOKEN_ALGS = ("RS256", "PS256", "ES256", "ES384", "EdDSA")
_HTTP_TIMEOUT_SECONDS = 10


class OidcError(RuntimeError):
    """Raised when an OIDC handshake, token exchange, or verification fails."""


class OidcAuthorizationError(OidcError):
    """Raised when an authenticated identity fails paper-kite's access policy."""


class OidcConfigError(OidcError):
    """Raised when OIDC is enabled but required configuration is incomplete."""


def load_env_file(path: str | Path | None = None, *, override: bool = False) -> bool:
    """Load KEY=VALUE lines from an env file into os.environ.

    Returns True if the file existed and was read. Existing environment
    variables are preserved unless ``override=True``.
    """
    target = Path(path) if path else Path(os.environ.get("PAPER_KITE_OIDC_ENV_FILE", str(DEFAULT_ENV_FILE)))
    if not target.is_file():
        return False
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and (override or key not in os.environ):
            os.environ[key] = value
    return True


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return default


def _parse_int(value: Any, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def sanitize_next_url(raw_next: str | None) -> str:
    """Return a safe local redirect path, defaulting to '/'."""
    if not raw_next:
        return "/"
    candidate = str(raw_next).strip()
    if not candidate or any(ch in candidate for ch in ("\r", "\n", "\x00")):
        return "/"
    if not candidate.startswith("/") or candidate.startswith("//") or candidate.startswith("/\\"):
        return "/"
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return "/"
    return candidate


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return _b64url_encode(digest)


def parse_cookies(cookie_header: str | None) -> dict[str, str]:
    """Parse an HTTP Cookie header into a simple dict."""
    if not cookie_header:
        return {}
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return {}
    return {name: morsel.value for name, morsel in jar.items()}


def format_set_cookie(
    name: str,
    value: str,
    *,
    max_age: int,
    secure: bool = False,
    http_only: bool = True,
    same_site: str = "Lax",
    path: str = "/",
) -> str:
    """Format a Set-Cookie header string."""
    parts = [f"{name}={value}", f"Path={path}", f"Max-Age={int(max_age)}", f"SameSite={same_site}"]
    if http_only:
        parts.append("HttpOnly")
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


@dataclass(frozen=True)
class OidcConfig:
    """Configuration for Pocket ID / generic OIDC authentication."""

    enabled: bool = False
    oidc_only: bool = True
    issuer: str = ""
    client_id: str = ""
    client_secret: str = ""
    provider_name: str = "Pocket ID"
    scopes: str = "openid email profile groups"
    allowed_group: str = ""
    allowed_emails: str = ""
    state_secret: str = ""
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    allowed_hosts: str = ""

    @property
    def allowed_emails_set(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower()
            for item in self.allowed_emails.split(",")
            if item.strip()
        )

    @property
    def allowed_groups_set(self) -> frozenset[str]:
        return frozenset(
            item.strip()
            for item in self.allowed_group.split(",")
            if item.strip()
        )

    @property
    def allowed_hosts_set(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower()
            for item in self.allowed_hosts.split(",")
            if item.strip()
        )

    def validate(self) -> None:
        """Fail closed if OIDC is enabled with incomplete configuration."""
        if not self.enabled:
            return
        missing = []
        if not self.issuer:
            missing.append("PAPER_KITE_OIDC_ISSUER")
        if not self.client_id:
            missing.append("PAPER_KITE_OIDC_CLIENT_ID")
        if not self.client_secret:
            missing.append("PAPER_KITE_OIDC_CLIENT_SECRET")
        if not self.state_secret:
            missing.append("PAPER_KITE_OIDC_STATE_SECRET")
        if missing:
            raise OidcConfigError(
                f"OIDC is enabled but missing required configuration: {', '.join(missing)}"
            )

    @classmethod
    def from_env(cls) -> OidcConfig:
        return cls.from_mapping(os.environ)

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> OidcConfig:
        def _get(key: str, default: Any = "") -> Any:
            return mapping.get(key, default)

        enabled = _parse_bool(_get("PAPER_KITE_OIDC_ENABLED", False), default=False)
        oidc_only = _parse_bool(_get("PAPER_KITE_OIDC_ONLY", True), default=True)
        issuer = str(_get("PAPER_KITE_OIDC_ISSUER", "") or "").strip().rstrip("/")
        client_id = str(_get("PAPER_KITE_OIDC_CLIENT_ID", "") or "").strip()
        client_secret = str(_get("PAPER_KITE_OIDC_CLIENT_SECRET", "") or "").strip()
        provider_name = (
            str(_get("PAPER_KITE_OIDC_PROVIDER_NAME", "Pocket ID") or "").strip()
            or "Pocket ID"
        )
        scopes = (
            str(_get("PAPER_KITE_OIDC_SCOPES", "openid email profile groups") or "").strip()
            or "openid email profile groups"
        )
        allowed_group = str(_get("PAPER_KITE_OIDC_ALLOWED_GROUP", "") or "").strip()
        allowed_emails = str(_get("PAPER_KITE_OIDC_ALLOWED_EMAILS", "") or "").strip()
        state_secret = str(_get("PAPER_KITE_OIDC_STATE_SECRET", "") or "").strip()
        session_ttl = _parse_int(
            _get("PAPER_KITE_OIDC_SESSION_TTL_SECONDS", DEFAULT_SESSION_TTL_SECONDS),
            DEFAULT_SESSION_TTL_SECONDS,
        )
        allowed_hosts = str(_get("PAPER_KITE_ALLOWED_HOSTS", "") or "").strip()

        return cls(
            enabled=enabled,
            oidc_only=oidc_only,
            issuer=issuer,
            client_id=client_id,
            client_secret=client_secret,
            provider_name=provider_name,
            scopes=scopes,
            allowed_group=allowed_group,
            allowed_emails=allowed_emails,
            state_secret=state_secret,
            session_ttl_seconds=max(60, session_ttl),
            allowed_hosts=allowed_hosts,
        )


@dataclass(frozen=True)
class OidcIdentity:
    """Verified identity extracted from an OIDC ID token and optional UserInfo."""

    issuer: str
    subject: str
    email: str
    email_verified: bool
    display_name: str
    groups: tuple[str, ...] = ()
    sid: str = ""
    id_token: str = ""
    exp: int = 0


def _header_value(headers: Mapping[str, str], name: str) -> str:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return str(v)
    return ""


class OidcService:
    """Stateless OIDC Authorization Code + PKCE client backed by signed cookies."""

    def __init__(
        self,
        config: OidcConfig | None = None,
        *,
        session_factory: Callable[[], requests.Session] | None = None,
        state_secret: bytes | None = None,
    ) -> None:
        self.config = config or OidcConfig.from_env()
        self._session_factory = session_factory or requests.Session

        if state_secret is not None:
            self._state_secret = state_secret
        elif self.config.state_secret:
            self._state_secret = self.config.state_secret.encode("utf-8")
        elif self.config.client_secret:
            self._state_secret = hashlib.sha256(
                f"paper-kite-oidc-state:{self.config.client_secret}".encode("utf-8")
            ).digest()
        else:
            self._state_secret = secrets.token_bytes(32)

        self._lock = threading.Lock()
        self._discovery: dict[str, Any] | None = None
        self._discovery_expires_at: float = 0.0
        self._jwks: jwt.PyJWKSet | None = None
        self._jwks_expires_at: float = 0.0

    def is_https_request(self, headers: Mapping[str, str]) -> bool:
        proto = _header_value(headers, "X-Forwarded-Proto").split(",")[0].strip().lower()
        return proto == "https"

    def origin_for_headers(self, headers: Mapping[str, str], *, fallback_host: str = "127.0.0.1:8795") -> str:
        proto = _header_value(headers, "X-Forwarded-Proto").split(",")[0].strip().lower()
        if proto not in ("http", "https"):
            proto = "http"
        host = (
            _header_value(headers, "X-Forwarded-Host").split(",")[0].strip()
            or _header_value(headers, "Host").strip()
            or fallback_host
        )
        return f"{proto}://{host}"

    def is_host_allowed(self, headers: Mapping[str, str]) -> bool:
        allowed = self.config.allowed_hosts_set
        if not allowed:
            return True
        host = _header_value(headers, "Host").strip().lower()
        if not host:
            return False
        return host in allowed

    def is_origin_allowed(self, headers: Mapping[str, str]) -> bool:
        """CSRF check: when Origin or Referer is present on POST, ensure it matches Host."""
        origin = _header_value(headers, "Origin").strip()
        referer = _header_value(headers, "Referer").strip()
        candidate = origin or referer
        if not candidate:
            return True
        try:
            parsed = urllib.parse.urlsplit(candidate)
        except Exception:
            return False
        host = _header_value(headers, "Host").strip().lower()
        if not parsed.netloc or not host:
            return False
        return parsed.netloc.lower() == host

    def callback_url_for(self, headers: Mapping[str, str]) -> str:
        return f"{self.origin_for_headers(headers)}/auth/oidc/callback"

    def post_logout_url_for(self, headers: Mapping[str, str], *, target_path: str = "/login") -> str:
        path = target_path if target_path.startswith("/") else f"/{target_path}"
        return f"{self.origin_for_headers(headers)}{path}"

    def _get_discovery(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if not self.config.issuer:
            raise OidcConfigError("OIDC issuer is not configured.")

        now = time.time()
        with self._lock:
            if not force_refresh and self._discovery is not None and now < self._discovery_expires_at:
                return self._discovery

        url = f"{self.config.issuer}/.well-known/openid-configuration"
        try:
            with self._session_factory() as session:
                response = session.get(url, timeout=_HTTP_TIMEOUT_SECONDS)
                response.raise_for_status()
                doc = response.json()
        except Exception as exc:
            raise OidcError(f"Failed to load OIDC discovery metadata: {exc}") from exc

        for required in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not doc.get(required):
                raise OidcError(f"OIDC discovery metadata is missing {required!r}.")

        with self._lock:
            self._discovery = doc
            self._discovery_expires_at = time.time() + _DISCOVERY_CACHE_TTL_SECONDS
        return doc

    def _get_jwks(self, jwks_uri: str, *, force_refresh: bool = False) -> jwt.PyJWKSet:
        now = time.time()
        with self._lock:
            if not force_refresh and self._jwks is not None and now < self._jwks_expires_at:
                return self._jwks

        try:
            with self._session_factory() as session:
                response = session.get(jwks_uri, timeout=_HTTP_TIMEOUT_SECONDS)
                response.raise_for_status()
                payload = response.json()
            jwk_set = jwt.PyJWKSet.from_dict(payload)
        except Exception as exc:
            raise OidcError(f"Failed to load OIDC JWKS: {exc}") from exc

        with self._lock:
            self._jwks = jwk_set
            self._jwks_expires_at = time.time() + _JWKS_CACHE_TTL_SECONDS
        return jwk_set

    def _sign_payload(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        encoded = _b64url_encode(raw)
        sig = hmac.new(self._state_secret, encoded.encode("ascii"), hashlib.sha256).digest()
        return f"{encoded}.{_b64url_encode(sig)}"

    def _verify_payload(
        self,
        cookie_value: str | None,
        *,
        expected_type: str,
        label: str,
    ) -> dict[str, Any]:
        if not cookie_value or "." not in cookie_value:
            raise OidcError(f"Missing or malformed {label}.")
        encoded, presented_sig = cookie_value.split(".", 1)
        expected_sig = _b64url_encode(
            hmac.new(self._state_secret, encoded.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(expected_sig, presented_sig):
            raise OidcError(f"Invalid {label} signature.")
        try:
            payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
        except Exception as exc:
            raise OidcError(f"Malformed {label} payload.") from exc
        if not isinstance(payload, dict) or payload.get("typ") != expected_type:
            raise OidcError(f"Unexpected {label} type.")
        if int(payload.get("exp", 0)) < int(time.time()):
            raise OidcError(f"{label.capitalize()} has expired; please sign in again.")
        return payload

    def begin_login(self, headers: Mapping[str, str], *, next_url: str = "/") -> tuple[str, str]:
        """Build an authorization URL (PKCE S256 + nonce) and signed transaction cookie."""
        self.config.validate()
        if not self.config.enabled:
            raise OidcError("OIDC is not enabled.")

        discovery = self._get_discovery()
        state = _b64url_encode(secrets.token_bytes(24))
        nonce = _b64url_encode(secrets.token_bytes(24))
        code_verifier = _b64url_encode(secrets.token_bytes(32))
        redirect_uri = self.callback_url_for(headers)
        safe_next = sanitize_next_url(next_url)

        tx_cookie = self._sign_payload(
            {
                "typ": "oidc_tx",
                "state": state,
                "nonce": nonce,
                "verifier": code_verifier,
                "next": safe_next,
                "redirect_uri": redirect_uri,
                "exp": int(time.time()) + OIDC_TRANSACTION_TTL_SECONDS,
            }
        )

        params = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": redirect_uri,
            "scope": self.config.scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": _pkce_challenge(code_verifier),
            "code_challenge_method": "S256",
        }
        auth_endpoint = str(discovery["authorization_endpoint"])
        separator = "&" if "?" in auth_endpoint else "?"
        return f"{auth_endpoint}{separator}{urllib.parse.urlencode(params)}", tx_cookie

    def complete_login(
        self,
        *,
        code: str,
        returned_state: str,
        cookie_value: str | None,
    ) -> tuple[OidcIdentity, str]:
        """Exchange authorization code, verify ID token, and return (identity, next_url)."""
        self.config.validate()
        if not self.config.enabled:
            raise OidcError("OIDC is not enabled.")
        if not code:
            raise OidcError("Missing OIDC authorization code.")

        tx = self._verify_payload(
            cookie_value,
            expected_type="oidc_tx",
            label="OIDC transaction cookie",
        )
        if not returned_state or not hmac.compare_digest(str(tx.get("state", "")), returned_state):
            raise OidcError("OIDC state mismatch.")

        discovery = self._get_discovery()
        form_data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": str(tx["redirect_uri"]),
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "code_verifier": str(tx["verifier"]),
        }

        try:
            with self._session_factory() as session:
                token_resp = session.post(
                    discovery["token_endpoint"],
                    data=form_data,
                    timeout=_HTTP_TIMEOUT_SECONDS,
                )
                token_resp.raise_for_status()
                token_body = token_resp.json()
        except Exception as exc:
            raise OidcError(f"OIDC token exchange failed: {exc}") from exc

        id_token = token_body.get("id_token")
        if not id_token:
            raise OidcError("OIDC token response did not contain an id_token.")

        claims = self._decode_id_token(str(id_token), discovery)
        expected_nonce = str(tx.get("nonce", ""))
        presented_nonce = str(claims.get("nonce", ""))
        if not expected_nonce or not hmac.compare_digest(expected_nonce, presented_nonce):
            raise OidcError("OIDC nonce mismatch.")

        subject = str(claims.get("sub", "")).strip()
        if not subject:
            raise OidcError("OIDC ID token did not include a subject.")

        email = str(claims.get("email", "")).strip()
        raw_email_verified = claims.get("email_verified")
        email_verified = raw_email_verified is True
        raw_groups = claims.get("groups")
        display_name = str(
            claims.get("name")
            or claims.get("preferred_username")
            or email
            or subject
        ).strip()

        need_userinfo = (
            not email
            or raw_email_verified is None
            or raw_groups is None
        )
        if need_userinfo and discovery.get("userinfo_endpoint") and token_body.get("access_token"):
            userinfo = self._fetch_userinfo(
                str(discovery["userinfo_endpoint"]),
                str(token_body["access_token"]),
            )
            if not email:
                email = str(userinfo.get("email", "")).strip()
            if raw_email_verified is None and "email_verified" in userinfo:
                email_verified = userinfo.get("email_verified") is True
            if raw_groups is None:
                raw_groups = userinfo.get("groups")
            if display_name == subject:
                display_name = str(
                    userinfo.get("name")
                    or userinfo.get("preferred_username")
                    or email
                    or subject
                ).strip()

        groups = tuple(str(g) for g in raw_groups) if isinstance(raw_groups, list) else ()
        id_exp = _parse_int(claims.get("exp"), 0)
        identity = OidcIdentity(
            issuer=str(discovery["issuer"]).rstrip("/"),
            subject=subject,
            email=email,
            email_verified=email_verified,
            display_name=display_name,
            groups=groups,
            sid=str(claims.get("sid", "")).strip(),
            id_token=str(id_token),
            exp=id_exp,
        )
        return identity, sanitize_next_url(str(tx.get("next", "/")))

    def authorize_identity(self, identity: OidcIdentity) -> None:
        """Enforce verified email, allowed_emails, and allowed_group policies."""
        if not identity.email_verified:
            raise OidcAuthorizationError("Your account email address is not verified.")

        allowed_emails = self.config.allowed_emails_set
        if allowed_emails:
            if not identity.email or identity.email.strip().lower() not in allowed_emails:
                raise OidcAuthorizationError("Your email address is not authorized for paper-kite.")

        allowed_groups = self.config.allowed_groups_set
        if allowed_groups:
            if not any(group in allowed_groups for group in identity.groups):
                raise OidcAuthorizationError("Your account does not belong to an authorized group.")

    def create_session_cookie(self, identity: OidcIdentity) -> tuple[str, int]:
        """Create an HMAC-signed session cookie payload and return (cookie, ttl_seconds)."""
        now = int(time.time())
        configured_ttl = max(60, int(self.config.session_ttl_seconds))
        exp = now + configured_ttl
        if identity.exp and identity.exp > now:
            exp = min(exp, int(identity.exp))
        ttl = max(60, exp - now)
        payload: dict[str, Any] = {
            "typ": "session",
            "sub": identity.subject,
            "email": identity.email,
            "name": identity.display_name,
            "groups": list(identity.groups),
            "iat": now,
            "exp": now + ttl,
        }
        if identity.id_token and len(identity.id_token) <= 3000:
            payload["id_token"] = identity.id_token
        return self._sign_payload(payload), ttl

    def verify_session_cookie(self, cookie_value: str | None) -> dict[str, Any] | None:
        """Verify an HMAC-signed session cookie; return payload dict or None."""
        if not cookie_value:
            return None
        try:
            payload = self._verify_payload(
                cookie_value,
                expected_type="session",
                label="session cookie",
            )
        except OidcError:
            return None
        if not str(payload.get("sub", "")).strip():
            return None
        return payload

    def build_logout_url(
        self,
        headers: Mapping[str, str],
        *,
        id_token_hint: str | None = None,
        target_path: str = "/login",
    ) -> str | None:
        """Build the RP-Initiated Logout URL if discovery exposes end_session_endpoint."""
        if not self.config.enabled:
            return None
        try:
            discovery = self._get_discovery()
        except OidcError as exc:
            logger.warning("Skipping OIDC RP-initiated logout; discovery failed: %s", exc)
            return None

        end_session = str(discovery.get("end_session_endpoint", "")).strip()
        if not end_session:
            return None

        params: dict[str, str] = {
            "post_logout_redirect_uri": self.post_logout_url_for(headers, target_path=target_path),
        }
        if self.config.client_id:
            params["client_id"] = self.config.client_id
        if id_token_hint:
            params["id_token_hint"] = id_token_hint

        separator = "&" if "?" in end_session else "?"
        return f"{end_session}{separator}{urllib.parse.urlencode(params)}"

    def _decode_id_token(self, id_token: str, discovery: dict[str, Any]) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OidcError(f"Malformed OIDC ID token header: {exc}") from exc

        kid = header.get("kid")
        alg = header.get("alg")
        if alg not in _SUPPORTED_ID_TOKEN_ALGS:
            raise OidcError(f"Unsupported OIDC ID token algorithm: {alg!r}.")

        jwks_uri = str(discovery["jwks_uri"])
        jwk_set = self._get_jwks(jwks_uri)
        try:
            signing_key = self._select_signing_key(jwk_set, kid)
        except OidcError:
            jwk_set = self._get_jwks(jwks_uri, force_refresh=True)
            signing_key = self._select_signing_key(jwk_set, kid)

        try:
            return jwt.decode(
                id_token,
                signing_key.key,
                algorithms=[alg],
                audience=self.config.client_id,
                issuer=discovery["issuer"],
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"OIDC ID token verification failed: {exc}") from exc

    @staticmethod
    def _select_signing_key(jwk_set: jwt.PyJWKSet, kid: str | None) -> jwt.PyJWK:
        if kid:
            for key in jwk_set.keys:
                if key.key_id == kid:
                    return key
            raise OidcError(f"Signing key {kid!r} not found in JWKS.")
        if len(jwk_set.keys) == 1:
            return jwk_set.keys[0]
        raise OidcError("OIDC ID token header is missing 'kid'.")

    def _fetch_userinfo(self, userinfo_endpoint: str, access_token: str) -> dict[str, Any]:
        try:
            with self._session_factory() as session:
                resp = session.get(
                    userinfo_endpoint,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=_HTTP_TIMEOUT_SECONDS,
                )
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:
            logger.warning("Failed to fetch OIDC userinfo: %s", exc)
            return {}
