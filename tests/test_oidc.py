"""Unit and HTTP integration tests for paper-kite Pocket ID OIDC."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import oidc
import server

ISSUER = "https://id.example.test"
CLIENT_ID = "paper-kite-test-client"
CLIENT_SECRET = "paper-kite-test-secret"
ADMIN_EMAIL = "admin@example.test"
STATE_SECRET = "0123456789abcdef" * 4


def _b64url_uint(val: int) -> str:
    raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _make_rsa_key(kid: str = "kid-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = private_key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "use": "sig",
        "kid": kid,
        "alg": "RS256",
        "n": _b64url_uint(pub.n),
        "e": _b64url_uint(pub.e),
    }
    return private_key, jwk


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    def __init__(self, handlers: dict[str, Any]) -> None:
        self._handlers = handlers

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        fn = self._handlers["get"]
        return fn(url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        fn = self._handlers["post"]
        return fn(url, **kwargs)


def _make_service(private_key, jwk, *, extra_config: dict[str, Any] | None = None, token_claims_override: dict[str, Any] | None = None):
    discovery = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/api/oidc/token",
        "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
        "userinfo_endpoint": f"{ISSUER}/api/oidc/userinfo",
        "end_session_endpoint": f"{ISSUER}/api/oidc/end-session",
    }
    state: dict[str, Any] = {
        "jwks": {"keys": [jwk]},
        "last_nonce": "",
        "token_override": token_claims_override or {},
        "kid": jwk["kid"],
        "key": private_key,
    }

    def handle_get(url: str, **kwargs: Any) -> _FakeResponse:
        if url.endswith("/.well-known/openid-configuration"):
            return _FakeResponse(discovery)
        if url.endswith("/.well-known/jwks.json"):
            return _FakeResponse(state["jwks"])
        if url.endswith("/api/oidc/userinfo"):
            return _FakeResponse({"email": ADMIN_EMAIL, "email_verified": True, "groups": ["admins"]})
        raise AssertionError(f"Unexpected GET {url}")

    def handle_post(url: str, data: dict[str, Any] | None = None, **kwargs: Any) -> _FakeResponse:
        assert url == discovery["token_endpoint"]
        assert data is not None
        assert data["client_id"] == CLIENT_ID
        assert data["client_secret"] == CLIENT_SECRET
        assert data["code_verifier"]
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "user-sub-123",
            "email": ADMIN_EMAIL,
            "email_verified": True,
            "name": "Test Admin",
            "groups": ["admins"],
            "nonce": state["last_nonce"],
            "iat": now,
            "exp": now + 3600,
        }
        claims.update(state["token_override"])
        id_token = jwt.encode(claims, state["key"], algorithm="RS256", headers={"kid": state["kid"]})
        return _FakeResponse({"id_token": id_token, "access_token": "fake-access-token"})

    cfg_map = {
        "PAPER_KITE_OIDC_ENABLED": "true",
        "PAPER_KITE_OIDC_ONLY": "true",
        "PAPER_KITE_OIDC_ISSUER": ISSUER,
        "PAPER_KITE_OIDC_CLIENT_ID": CLIENT_ID,
        "PAPER_KITE_OIDC_CLIENT_SECRET": CLIENT_SECRET,
        "PAPER_KITE_OIDC_SCOPES": "openid email profile groups",
        "PAPER_KITE_OIDC_ALLOWED_GROUP": "admins",
        "PAPER_KITE_OIDC_ALLOWED_EMAILS": f"{ADMIN_EMAIL},alt-admin@example.test",
        "PAPER_KITE_OIDC_STATE_SECRET": STATE_SECRET,
        "PAPER_KITE_OIDC_SESSION_TTL_SECONDS": "2592000",
        "PAPER_KITE_ALLOWED_HOSTS": "127.0.0.1:8795,localhost:8795",
    }
    if extra_config:
        cfg_map.update(extra_config)

    cfg = oidc.OidcConfig.from_mapping(cfg_map)
    svc = oidc.OidcService(
        cfg,
        session_factory=lambda: _FakeSession({"get": handle_get, "post": handle_post}),
    )
    return svc, state


def _extract_query(url: str) -> dict[str, str]:
    parsed = urllib.parse.urlsplit(url)
    return {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/dashboard?tab=1", "/dashboard?tab=1"),
        ("", "/"),
        (None, "/"),
        ("//evil.example/phish", "/"),
        ("/\\evil.example/phish", "/"),
        ("https://evil.example/phish", "/"),
        ("javascript:alert(1)", "/"),
        ("/ok\r\nInjected: yes", "/"),
    ],
)
def test_sanitize_next_url(raw, expected):
    assert oidc.sanitize_next_url(raw) == expected


def test_begin_and_complete_login_happy_path():
    priv, jwk = _make_rsa_key()
    svc, state = _make_service(priv, jwk)
    headers = {"Host": "127.0.0.1:8795"}

    auth_url, tx_cookie = svc.begin_login(headers, next_url="/?view=holdings")
    params = _extract_query(auth_url)
    assert params["client_id"] == CLIENT_ID
    assert params["redirect_uri"] == "http://127.0.0.1:8795/auth/oidc/callback"
    assert params["code_challenge_method"] == "S256"
    assert params["scope"] == "openid email profile groups"

    # Extract nonce and verify PKCE challenge matches verifier
    tx_payload = svc._verify_payload(tx_cookie, expected_type="oidc_tx", label="tx")
    expected_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(tx_payload["verifier"].encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert params["code_challenge"] == expected_challenge

    state["last_nonce"] = tx_payload["nonce"]
    identity, next_url = svc.complete_login(code="auth-code-1", returned_state=params["state"], cookie_value=tx_cookie)
    svc.authorize_identity(identity)

    assert identity.subject == "user-sub-123"
    assert identity.email == ADMIN_EMAIL
    assert identity.email_verified is True
    assert "admins" in identity.groups
    assert next_url == "/?view=holdings"

    session_cookie, ttl = svc.create_session_cookie(identity)
    assert 60 <= ttl <= 3600  # clamped to ID token exp
    verified = svc.verify_session_cookie(session_cookie)
    assert verified is not None and verified["sub"] == "user-sub-123"


def test_state_mismatch_rejected():
    priv, jwk = _make_rsa_key()
    svc, state = _make_service(priv, jwk)
    _, tx_cookie = svc.begin_login({"Host": "127.0.0.1:8795"})
    tx_payload = svc._verify_payload(tx_cookie, expected_type="oidc_tx", label="tx")
    state["last_nonce"] = tx_payload["nonce"]

    with pytest.raises(oidc.OidcError, match="state mismatch"):
        svc.complete_login(code="code", returned_state="wrong-state", cookie_value=tx_cookie)


def test_nonce_mismatch_rejected():
    priv, jwk = _make_rsa_key()
    svc, state = _make_service(priv, jwk)
    auth_url, tx_cookie = svc.begin_login({"Host": "127.0.0.1:8795"})
    params = _extract_query(auth_url)
    state["last_nonce"] = "wrong-nonce"

    with pytest.raises(oidc.OidcError, match="nonce mismatch"):
        svc.complete_login(code="code", returned_state=params["state"], cookie_value=tx_cookie)


def test_tampered_and_expired_cookies_rejected():
    priv, jwk = _make_rsa_key()
    svc, _ = _make_service(priv, jwk)
    ident = oidc.OidcIdentity(
        issuer=ISSUER,
        subject="sub-1",
        email=ADMIN_EMAIL,
        email_verified=True,
        display_name="Test Admin",
        groups=("admins",),
    )
    good, _ = svc.create_session_cookie(ident)
    assert svc.verify_session_cookie(good) is not None
    assert svc.verify_session_cookie(good[:-2] + "XX") is None
    assert svc.verify_session_cookie("not-a-cookie") is None

    expired = svc._sign_payload({"typ": "session", "sub": "sub-1", "exp": int(time.time()) - 10})
    assert svc.verify_session_cookie(expired) is None


@pytest.mark.parametrize(
    "claims_override,err_match",
    [
        ({"email_verified": False}, "not verified"),
        ({"email_verified": "true"}, "not verified"),
        ({"email": "intruder@example.com"}, "not authorized"),
        ({"groups": ["users"]}, "authorized group"),
        ({"groups": []}, "authorized group"),
    ],
)
def test_authorization_policy_rejects_bad_identity(claims_override, err_match):
    priv, jwk = _make_rsa_key()
    svc, state = _make_service(priv, jwk, token_claims_override=claims_override)
    auth_url, tx_cookie = svc.begin_login({"Host": "127.0.0.1:8795"})
    params = _extract_query(auth_url)
    tx_payload = svc._verify_payload(tx_cookie, expected_type="oidc_tx", label="tx")
    state["last_nonce"] = tx_payload["nonce"]

    identity, _ = svc.complete_login(code="code", returned_state=params["state"], cookie_value=tx_cookie)
    with pytest.raises(oidc.OidcAuthorizationError, match=err_match):
        svc.authorize_identity(identity)


def test_jwks_rotation_on_unknown_kid():
    priv1, jwk1 = _make_rsa_key("kid-1")
    priv2, jwk2 = _make_rsa_key("kid-2")
    svc, state = _make_service(priv1, jwk1)

    auth_url, tx_cookie = svc.begin_login({"Host": "127.0.0.1:8795"})
    params = _extract_query(auth_url)
    tx_payload = svc._verify_payload(tx_cookie, expected_type="oidc_tx", label="tx")

    # Rotate key on the IdP side
    state["jwks"] = {"keys": [jwk2]}
    state["kid"] = "kid-2"
    state["key"] = priv2
    state["last_nonce"] = tx_payload["nonce"]

    identity, _ = svc.complete_login(code="code", returned_state=params["state"], cookie_value=tx_cookie)
    assert identity.subject == "user-sub-123"


def test_logout_url_built():
    priv, jwk = _make_rsa_key()
    svc, _ = _make_service(priv, jwk)
    url = svc.build_logout_url({"Host": "127.0.0.1:8795"}, id_token_hint="idtok", target_path="/login")
    assert url is not None
    assert url.startswith(f"{ISSUER}/api/oidc/end-session?")
    q = _extract_query(url)
    assert q["client_id"] == CLIENT_ID
    assert q["id_token_hint"] == "idtok"
    assert q["post_logout_redirect_uri"] == "http://127.0.0.1:8795/login"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@pytest.fixture
def live_server(monkeypatch):
    priv, jwk = _make_rsa_key()
    svc, state = _make_service(priv, jwk, extra_config={"PAPER_KITE_ALLOWED_HOSTS": ""})
    monkeypatch.setattr(server, "AUTH_MODE", "oidc")
    monkeypatch.setattr(server, "oidc", oidc)
    monkeypatch.setattr(server, "OIDC_SERVICE", svc)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port, svc, state
    httpd.shutdown()
    httpd.server_close()


def _http_get(url: str, headers: dict[str, str] | None = None):
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8")


def _http_post(url: str, data: dict[str, Any], headers: dict[str, str] | None = None):
    opener = urllib.request.build_opener(_NoRedirect)
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(data).encode("utf-8"), headers=hdrs, method="POST")
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8")


def test_http_routes_and_auth_enforcement(live_server):
    port, svc, _ = live_server
    base = f"http://127.0.0.1:{port}"

    # /healthz is public
    status, _, body = _http_get(f"{base}/healthz")
    assert status == 200
    assert json.loads(body)["ok"] is True

    # / redirects to /login
    status, hdrs, _ = _http_get(f"{base}/")
    assert status == 302
    assert hdrs["Location"] == "/login?next=%2F"

    # /api/state requires auth
    status, _, body = _http_get(f"{base}/api/state")
    assert status == 401
    assert "Authentication required" in body

    # /auth/login redirects to IdP authorize with PKCE S256 and HttpOnly tx cookie
    status, hdrs, _ = _http_get(f"{base}/auth/login?next=/")
    assert status == 302
    assert hdrs["Location"].startswith(f"{ISSUER}/authorize?")
    assert "code_challenge_method=S256" in hdrs["Location"]
    assert "HttpOnly" in hdrs["Set-Cookie"]
    assert "SameSite=Lax" in hdrs["Set-Cookie"]

    # /auth/logout clears cookies and redirects to end_session_endpoint
    status, hdrs, _ = _http_get(f"{base}/auth/logout")
    assert status == 302
    assert hdrs["Location"].startswith(f"{ISSUER}/api/oidc/end-session?")

    # Cross-origin POST is rejected
    status, _, _ = _http_post(f"{base}/api/reset", {}, headers={"Origin": "https://evil.example"})
    assert status == 403


def test_http_fail_closed_when_misconfigured(monkeypatch):
    bad_cfg = oidc.OidcConfig.from_mapping({"PAPER_KITE_OIDC_ENABLED": "true"})
    monkeypatch.setattr(server, "AUTH_MODE", "oidc")
    monkeypatch.setattr(server, "oidc", oidc)
    monkeypatch.setattr(server, "OIDC_SERVICE", oidc.OidcService(bad_cfg))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        status, _, _ = _http_get(f"http://127.0.0.1:{port}/healthz")
        assert status == 200
        status, _, _ = _http_get(f"http://127.0.0.1:{port}/")
        assert status == 503
        status, _, _ = _http_get(f"http://127.0.0.1:{port}/api/state")
        assert status == 503
    finally:
        httpd.shutdown()
        httpd.server_close()
