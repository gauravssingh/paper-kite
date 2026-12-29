"""Official Kite Connect API daily session auth helper (stdlib only).

Reads KITE_API_KEY and KITE_API_SECRET from ~/.config/kite-connect/.env (or
PAPER_KITE_CONNECT_ENV_FILE / environment variables), exchanges Zerodha's daily
request_token for an access_token, stores the session in
~/.config/kite-connect/session.json (mode 0600), and verifies access using
read-only /user/profile and /user/margins calls.

Never returns api_secret or access_token in status/verify payloads.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

API_ROOT = "https://api.kite.trade"
LOGIN_URL_BASE = "https://kite.zerodha.com/connect/login"
DEFAULT_CONFIG_DIR = Path.home() / ".config" / "kite-connect"


def _env_path() -> Path:
    override = os.environ.get("PAPER_KITE_CONNECT_ENV_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_CONFIG_DIR / ".env"


def _session_path() -> Path:
    override = os.environ.get("PAPER_KITE_CONNECT_SESSION_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_CONFIG_DIR / "session.json"


def _parse_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def _is_placeholder(value: str) -> bool:
    v = (value or "").strip().lower()
    return not v or "your_" in v or v == "change-me"


def load_credentials() -> dict[str, str]:
    """Load KITE_API_KEY, KITE_API_SECRET, and KITE_REDIRECT_URL without exposing secrets."""
    path = _env_path()
    file_vals = _parse_env_file(path)
    api_key = (os.environ.get("KITE_API_KEY") or file_vals.get("KITE_API_KEY") or "").strip()
    api_secret = (os.environ.get("KITE_API_SECRET") or file_vals.get("KITE_API_SECRET") or "").strip()
    redirect_url = (
        os.environ.get("KITE_REDIRECT_URL")
        or file_vals.get("KITE_REDIRECT_URL")
        or "http://localhost:8795/callback"
    ).strip()
    return {
        "api_key": "" if _is_placeholder(api_key) else api_key,
        "api_secret": "" if _is_placeholder(api_secret) else api_secret,
        "redirect_url": redirect_url,
        "env_file_path": str(path),
        "env_file_exists": path.is_file(),
    }


def extract_request_token(text: str) -> str:
    """Accept either a raw request_token or a full redirect callback URL."""
    s = (text or "").strip()
    if "request_token=" in s:
        parsed = urllib.parse.urlparse(s)
        qs = urllib.parse.parse_qs(parsed.query)
        tokens = qs.get("request_token")
        if tokens:
            return tokens[0].strip()
    return s


def get_login_url() -> str | None:
    """Return the Zerodha Kite Connect OAuth login URL, or None if not configured."""
    creds = load_credentials()
    if not creds["api_key"]:
        return None
    return f"{LOGIN_URL_BASE}?v=3&api_key={urllib.parse.quote(creds['api_key'])}"


def _api_post_form(path: str, data: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        f"{API_ROOT}{path}",
        data=body,
        headers={
            "X-Kite-Version": "3",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _api_get(path: str, api_key: str, access_token: str) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{API_ROOT}{path}",
        headers={
            "X-Kite-Version": "3",
            "Authorization": f"token {api_key}:{access_token}",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _save_session(data: dict[str, Any]) -> None:
    sess_path = _session_path()
    sess_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(sess_path.parent, 0o700)
    except OSError:
        pass
    tmp = sess_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(sess_path)
    os.chmod(sess_path, 0o600)


def _load_session() -> dict[str, Any]:
    path = _session_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def clear_session() -> bool:
    """Remove saved session.json. Returns True if a file existed and was deleted."""
    path = _session_path()
    if path.is_file():
        path.unlink()
        return True
    return False


def exchange_request_token(raw_token_or_url: str) -> dict[str, Any]:
    """Exchange a Zerodha request_token for a daily access_token and save session.json."""
    creds = load_credentials()
    api_key = creds["api_key"]
    api_secret = creds["api_secret"]
    if not api_key or not api_secret:
        raise ValueError(f"KITE_API_KEY and KITE_API_SECRET are not configured in {creds['env_file_path']}")

    request_token = extract_request_token(raw_token_or_url)
    if not request_token:
        raise ValueError("Missing request_token.")

    checksum = hashlib.sha256(f"{api_key}{request_token}{api_secret}".encode("utf-8")).hexdigest()
    try:
        resp = _api_post_form(
            "/session/token",
            {
                "api_key": api_key,
                "request_token": request_token,
                "checksum": checksum,
            },
        )
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_msg = json.loads(err_body).get("message") or err_body
        except json.JSONDecodeError:
            err_msg = err_body
        raise RuntimeError(f"Token exchange failed ({exc.code}): {err_msg}") from exc

    data = resp.get("data") or {}
    access_token = data.get("access_token")
    if not access_token:
        raise RuntimeError("Kite Connect did not return an access_token.")

    session_record = {
        "user_id": data.get("user_id") or "",
        "user_name": data.get("user_name") or "",
        "login_time": data.get("login_time") or "",
        "access_token": access_token,
    }
    _save_session(session_record)
    return {
        "ok": True,
        "user_id": session_record["user_id"],
        "user_name": session_record["user_name"],
        "login_time": session_record["login_time"],
        "session_file_path": str(_session_path()),
    }


def verify_session() -> dict[str, Any]:
    """Call read-only /user/profile and /user/margins using the saved session."""
    creds = load_credentials()
    api_key = creds["api_key"]
    if not api_key:
        return {"ok": False, "error": f"KITE_API_KEY not configured in {creds['env_file_path']}"}
    sess = _load_session()
    access_token = str(sess.get("access_token") or "").strip()
    if not access_token:
        return {"ok": False, "error": "No saved Kite Connect session."}
    try:
        profile = (_api_get("/user/profile", api_key, access_token).get("data") or {})
        margins = (_api_get("/user/margins", api_key, access_token).get("data") or {})
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_msg = json.loads(err_body).get("message") or err_body
        except json.JSONDecodeError:
            err_msg = err_body
        return {"ok": False, "error": f"Session check failed ({exc.code}): {err_msg}", "expired": exc.code == 403}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    eq = margins.get("equity") or {}
    return {
        "ok": True,
        "user_id": profile.get("user_id") or sess.get("user_id") or "",
        "user_name": profile.get("user_name") or sess.get("user_name") or "",
        "broker": profile.get("broker") or "",
        "exchanges": list(profile.get("exchanges") or []),
        "equity_net_margin": round(float(eq.get("net") or 0.0), 2),
        "login_time": sess.get("login_time") or "",
    }


def get_status(*, verify: bool = False) -> dict[str, Any]:
    """Return a secret-free status snapshot for UI and API endpoints."""
    creds = load_credentials()
    sess = _load_session()
    configured = bool(creds["api_key"] and creds["api_secret"])
    has_session = bool(str(sess.get("access_token") or "").strip())

    out: dict[str, Any] = {
        "configured": configured,
        "env_file_path": creds["env_file_path"],
        "env_file_exists": creds["env_file_exists"],
        "session_file_path": str(_session_path()),
        "session_present": has_session,
        "redirect_url": creds["redirect_url"],
        "login_url": get_login_url() if configured else None,
        "user_id": str(sess.get("user_id") or ""),
        "user_name": str(sess.get("user_name") or ""),
        "login_time": str(sess.get("login_time") or ""),
        "verified": None,
        "verify_error": "",
        "broker": "",
        "exchanges": [],
        "equity_net_margin": None,
    }
    if verify and configured and has_session:
        res = verify_session()
        out["verified"] = bool(res.get("ok"))
        if res.get("ok"):
            out["user_id"] = res.get("user_id") or out["user_id"]
            out["user_name"] = res.get("user_name") or out["user_name"]
            out["broker"] = res.get("broker") or ""
            out["exchanges"] = res.get("exchanges") or []
            out["equity_net_margin"] = res.get("equity_net_margin")
        else:
            out["verify_error"] = str(res.get("error") or "Session verification failed.")
    return out
