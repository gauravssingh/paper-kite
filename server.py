#!/usr/bin/env python3
"""Self-hosted web server for the paper-kite Virtual Trading Dashboard.

Supports pluggable market data (`auto`, `yahoo`, `demo`, or read-only `kite` CLI)
and simple auth modes (`none`, `password`, or optional `oidc`).

SAFETY: When using the `kite` provider, it ONLY invokes read-only `kite`
subcommands (`market quote`, `market ltp`, `historical candles`, `margins charges`).
It NEVER places real orders, GTTs, or alerts.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import mimetypes
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import auth
import config
import doctor
import paper
import providers
import setup_wizard

config.load_all_env()

ROOT = Path(__file__).parent
WEB_DIR = ROOT / "web"
HOST = os.environ.get("PAPER_HOST", "127.0.0.1")
PORT = int(os.environ.get("PAPER_PORT", "8795"))
AUTH_MODE = config.resolve_auth_mode()
ALLOWED_HOSTS = {
    h.strip().lower() for h in os.environ.get("PAPER_ALLOWED_HOSTS", "").split(",") if h.strip()
}

PROVIDER = providers.create_provider()

# Optional OIDC service — imported lazily so PyJWT isn't required for default installs.
oidc = None
OIDC_SERVICE = None
if AUTH_MODE == "oidc":
    import oidc as _oidc

    oidc = _oidc
    OIDC_SERVICE = oidc.OidcService(oidc.OidcConfig.from_env())

PASSWORD_SERVICE = (
    auth.PasswordAuthService(
        os.environ.get("PAPER_PASSWORD", ""),
        username=os.environ.get("PAPER_USERNAME", "Trader"),
    )
    if AUTH_MODE == "password"
    else None
)

DEFAULT_WATCHLIST = [
    "NSE:NIFTYBEES",
    "NSE:JUNIORBEES",
    "NSE:GOLDBEES",
    "NSE:HDFCBANK",
    "NSE:ICICIBANK",
    "NSE:INFY",
    "NSE:TCS",
    "NSE:RELIANCE",
]

INTERVAL_DAYS = {
    "5minute": 5,
    "15minute": 10,
    "60minute": 30,
    "day": 180,
}

_lock = threading.Lock()
_quote_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_candle_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}

QUOTE_TTL = 3.0 if PROVIDER.name == "kite" else 15.0
CANDLE_TTL = 60.0 if PROVIDER.name == "kite" else 300.0


def _sanitize_next(raw_next: str | None) -> str:
    if not raw_next:
        return "/"
    candidate = str(raw_next).strip()
    if not candidate or any(ch in candidate for ch in ("\r", "\n", "\x00")):
        return "/"
    if not candidate.startswith("/") or candidate.startswith("//") or candidate.startswith("/\\"):
        return "/"
    return candidate


def _is_https_request(headers: Any) -> bool:
    proto = str(headers.get("X-Forwarded-Proto", "")).split(",")[0].strip().lower()
    return proto == "https"


def _is_host_allowed(headers: Any) -> bool:
    if not ALLOWED_HOSTS:
        return True
    host = str(headers.get("Host", "")).split(",")[0].strip().lower()
    return host in ALLOWED_HOSTS or host.split(":")[0] in ALLOWED_HOSTS


def _is_origin_allowed(headers: Any) -> bool:
    origin = str(headers.get("Origin", "")).strip()
    if not origin:
        return True
    parsed = urlparse(origin)
    host = str(headers.get("Host", "")).split(",")[0].strip().lower()
    return parsed.netloc.lower() == host or (bool(ALLOWED_HOSTS) and parsed.netloc.lower() in ALLOWED_HOSTS)


def ensure_watchlist(ledger: dict[str, Any]) -> list[str]:
    wl = ledger.get("watchlist")
    if not isinstance(wl, list) or not wl:
        ledger["watchlist"] = list(DEFAULT_WATCHLIST)
        paper.save_ledger(ledger)
    return ledger["watchlist"]


def get_quotes_cached(symbols: list[str]) -> dict[str, dict[str, Any]]:
    norm = list(dict.fromkeys(paper.normalize_symbol(s) for s in symbols if s.strip()))
    if not norm:
        return {}
    now = time.time()
    out: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for s in norm:
        cached = _quote_cache.get(s)
        if cached and (now - cached[0]) < QUOTE_TTL:
            out[s] = cached[1]
        else:
            missing.append(s)
    if missing:
        fetched = PROVIDER.fetch_quotes(missing)
        for s, q in fetched.items():
            if isinstance(q, dict):
                _quote_cache[s] = (now, q)
                out[s] = q
    return out


def get_candles_cached(symbol: str, interval: str) -> list[dict[str, Any]]:
    norm = paper.normalize_symbol(symbol)
    if interval not in INTERVAL_DAYS:
        interval = "day"
    key = (norm, interval)
    now = time.time()
    cached = _candle_cache.get(key)
    if cached and (now - cached[0]) < CANDLE_TTL:
        return cached[1]
    parsed = PROVIDER.fetch_candles(norm, interval)
    _candle_cache[key] = (now, parsed)
    return parsed


def build_state_payload() -> dict[str, Any]:
    with _lock:
        ledger = paper.load_ledger()
        watchlist = list(ensure_watchlist(ledger))
        holdings_raw = dict(ledger.get("holdings", {}))
        trades = list(ledger.get("trades", []))
        starting_cash = float(ledger.get("starting_cash", paper.DEFAULT_CASH))
        cash = float(ledger.get("cash", starting_cash))
        realized_pnl = float(ledger.get("realized_pnl", 0.0))
        total_charges = float(ledger.get("total_charges", 0.0))

    all_symbols = list(dict.fromkeys([*watchlist, *holdings_raw.keys()]))
    quotes = get_quotes_cached(all_symbols) if all_symbols else {}

    watchlist_items: list[dict[str, Any]] = []
    for sym in watchlist:
        q = quotes.get(sym, {})
        ohlc = q.get("ohlc", {})
        ltp = float(q.get("last_price", 0.0) or 0.0)
        prev_close = float(ohlc.get("close", 0.0) or 0.0)
        change = round(ltp - prev_close, 2) if prev_close else 0.0
        change_pct = round((change / prev_close) * 100.0, 2) if prev_close else 0.0
        watchlist_items.append(
            {
                "symbol": sym,
                "ltp": ltp,
                "prev_close": prev_close,
                "open": float(ohlc.get("open", 0.0) or 0.0),
                "high": float(ohlc.get("high", 0.0) or 0.0),
                "low": float(ohlc.get("low", 0.0) or 0.0),
                "change": change,
                "change_pct": change_pct,
                "volume": q.get("volume", 0),
                "upper_circuit": q.get("upper_circuit_limit", 0),
                "lower_circuit": q.get("lower_circuit_limit", 0),
                "last_trade_time": q.get("last_trade_time", ""),
                "instrument_token": q.get("instrument_token"),
            }
        )

    holdings_list: list[dict[str, Any]] = []
    invested = 0.0
    market_value = 0.0
    unrealized_pnl = 0.0
    for sym, pos in sorted(holdings_raw.items()):
        qty = int(pos["qty"])
        avg = float(pos["avg_price"])
        q = quotes.get(sym, {})
        ltp = float(q.get("last_price", avg) or avg)
        cost = qty * avg
        cur = qty * ltp
        pnl = cur - cost
        pnl_pct = (pnl / cost * 100.0) if cost else 0.0
        invested += cost
        market_value += cur
        unrealized_pnl += pnl
        holdings_list.append(
            {
                "symbol": sym,
                "qty": qty,
                "avg_price": round(avg, 2),
                "ltp": round(ltp, 2),
                "invested": round(cost, 2),
                "current_value": round(cur, 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
            }
        )

    total_equity = cash + market_value
    overall_pnl = total_equity - starting_cash
    overall_pnl_pct = (overall_pnl / starting_cash * 100.0) if starting_cash else 0.0
    profile = ledger.get("profile") if isinstance(ledger.get("profile"), dict) else {}

    return {
        "mode": "PAPER_TRADING",
        "auth_mode": AUTH_MODE,
        "provider": PROVIDER.info(),
        "profile": {
            "name": str(profile.get("name") or ""),
            "experience": str(profile.get("experience") or ""),
            "onboarded": bool(profile.get("onboarded", False)),
        },
        "ledger_path": str(paper.LEDGER_PATH),
        "summary": {
            "starting_cash": round(starting_cash, 2),
            "cash": round(cash, 2),
            "invested": round(invested, 2),
            "holdings_value": round(market_value, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "realized_pnl": round(realized_pnl, 2),
            "total_charges": round(total_charges, 2),
            "total_equity": round(total_equity, 2),
            "overall_pnl": round(overall_pnl, 2),
            "overall_pnl_pct": round(overall_pnl_pct, 2),
        },
        "watchlist": watchlist_items,
        "holdings": holdings_list,
        "trades": list(reversed(trades)),
    }


def execute_paper_order(payload: dict[str, Any]) -> dict[str, Any]:
    sym = paper.normalize_symbol(str(payload.get("symbol", "")))
    side = str(payload.get("side", "")).upper()
    note = str(payload.get("note", "") or "").strip()
    try:
        qty = int(payload.get("qty", 0))
    except (TypeError, ValueError):
        raise ValueError("Quantity must be a positive integer.")
    if side not in {"BUY", "SELL"}:
        raise ValueError("Side must be BUY or SELL.")
    if qty <= 0:
        raise ValueError("Quantity must be greater than 0.")

    raw_price = payload.get("price")
    if raw_price is not None and str(raw_price).strip() != "":
        price = float(raw_price)
        if price <= 0:
            raise ValueError("Price must be greater than 0.")
        price_source = "limit_sim"
    else:
        quotes = get_quotes_cached([sym])
        q = quotes.get(sym)
        if not q or not q.get("last_price"):
            raise ValueError(f"Could not fetch price for {sym}.")
        price = float(q["last_price"])
        price_source = f"{PROVIDER.name}_ltp"

    charges_detail = PROVIDER.fetch_charges(sym, side, qty, price)
    charges = round(float(charges_detail.get("total", 0.0)), 2)
    gross = round(price * qty, 2)

    with _lock:
        ledger = paper.load_ledger()
        holdings = ledger.setdefault("holdings", {})
        if side == "BUY":
            total_cost = round(gross + charges, 2)
            if total_cost > ledger["cash"] + 1e-6:
                raise ValueError(
                    f"Insufficient virtual cash. Need ₹{total_cost:,.2f}, have ₹{ledger['cash']:,.2f}."
                )
            existing = holdings.get(sym, {"qty": 0, "avg_price": 0.0})
            new_qty = existing["qty"] + qty
            new_avg = ((existing["qty"] * existing["avg_price"]) + gross) / new_qty
            holdings[sym] = {"qty": new_qty, "avg_price": round(new_avg, 4)}
            ledger["cash"] = round(ledger["cash"] - total_cost, 2)
            realized = 0.0
            net = -total_cost
        else:
            existing = holdings.get(sym)
            if not existing or existing["qty"] < qty:
                owned = existing["qty"] if existing else 0
                raise ValueError(f"Insufficient holdings for {sym}. Own {owned}, tried to sell {qty}.")
            proceeds = round(gross - charges, 2)
            cost_basis = existing["avg_price"] * qty
            realized = round(gross - cost_basis - charges, 2)
            remaining = existing["qty"] - qty
            if remaining == 0:
                del holdings[sym]
            else:
                existing["qty"] = remaining
            ledger["cash"] = round(ledger["cash"] + proceeds, 2)
            ledger["realized_pnl"] = round(ledger["realized_pnl"] + realized, 2)
            net = proceeds

        ledger["total_charges"] = round(ledger["total_charges"] + charges, 2)
        trade = {
            "id": len(ledger["trades"]) + 1,
            "timestamp": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "side": side,
            "product": "CNC",
            "symbol": sym,
            "qty": qty,
            "price": round(price, 2),
            "price_source": price_source,
            "gross": gross,
            "charges": charges,
            "net": net,
            "realized_pnl": realized,
            "note": note,
        }
        ledger["trades"].append(trade)
        paper.save_ledger(ledger)
    return {"trade": trade, "charges_detail": charges_detail}


def _validate_backup_ledger(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError("Backup file must be a JSON object.")
    required = ("starting_cash", "cash", "holdings", "trades")
    for key in required:
        if key not in obj:
            raise ValueError(f"Invalid backup: missing required field '{key}'.")
    starting_cash = float(obj["starting_cash"])
    cash = float(obj["cash"])
    if starting_cash <= 0 or cash < 0:
        raise ValueError("Invalid backup: cash values out of range.")
    if not isinstance(obj["holdings"], dict) or not isinstance(obj["trades"], list):
        raise ValueError("Invalid backup: holdings must be an object and trades must be a list.")
    restored = dict(obj)
    restored["starting_cash"] = round(starting_cash, 2)
    restored["cash"] = round(cash, 2)
    restored["realized_pnl"] = round(float(obj.get("realized_pnl", 0.0)), 2)
    restored["total_charges"] = round(float(obj.get("total_charges", 0.0)), 2)
    return restored


def _render_auth_page(title: str, body_html: str) -> bytes:
    doc = f"""<!doctype html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)} — paper-kite</title>
  <style>
    :root {{ color-scheme: dark; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      background: #0b0f17; color: #e2e8f0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    .card {{
      width: min(400px, 92vw); padding: 28px; border-radius: 12px;
      background: #111827; border: 1px solid #232c3f;
      box-shadow: 0 20px 50px rgba(0,0,0,0.45);
    }}
    .brand {{ font-size: 20px; font-weight: 700; letter-spacing: -0.02em; margin-bottom: 6px; }}
    .sub {{ font-size: 13px; color: #94a3b8; margin-bottom: 20px; line-height: 1.5; }}
    label {{ display: block; font-size: 12px; color: #94a3b8; margin-bottom: 6px; }}
    input[type="password"] {{
      width: 100%; padding: 10px 12px; border-radius: 8px; margin-bottom: 14px;
      background: #0b0f17; border: 1px solid #2c3852; color: #f8fafc; font-size: 14px;
    }}
    .btn {{
      display: block; width: 100%; text-align: center; text-decoration: none;
      padding: 11px 16px; border-radius: 8px; border: none; cursor: pointer;
      background: #2563eb; color: #fff; font-weight: 600; font-size: 14px;
    }}
    .btn:hover {{ background: #1d4ed8; }}
    .err {{
      padding: 10px 12px; border-radius: 8px; margin-bottom: 16px;
      background: rgba(239,68,68,0.12); border: 1px solid rgba(239,68,68,0.35);
      color: #fca5a5; font-size: 13px; line-height: 1.4;
    }}
    .meta {{ margin-top: 16px; font-size: 12px; color: #64748b; text-align: center; }}
  </style>
</head>
<body>
  <main class="card">
    <div class="brand">paper-kite</div>
    {body_html}
  </main>
</body>
</html>"""
    return doc.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(
        self,
        code: int,
        obj: Any,
        *,
        cookies: list[str] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        for c in cookies or ():
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code: int, body: bytes, *, cookies: list[str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for c in cookies or ():
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, *, code: int = 302, cookies: list[str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        for c in cookies or ():
            self.send_header("Set-Cookie", c)
        self.end_headers()

    def _cookies(self) -> dict[str, str]:
        return auth.parse_cookies(self.headers.get("Cookie"))

    def _current_session(self) -> dict[str, Any] | None:
        if AUTH_MODE == "password" and PASSWORD_SERVICE:
            return PASSWORD_SERVICE.verify_session_cookie(self._cookies().get(auth.SESSION_COOKIE))
        if AUTH_MODE == "oidc" and OIDC_SERVICE and oidc:
            return OIDC_SERVICE.verify_session_cookie(self._cookies().get(oidc.OIDC_SESSION_COOKIE))
        return None

    def _is_secure(self) -> bool:
        if AUTH_MODE == "oidc" and OIDC_SERVICE:
            return OIDC_SERVICE.is_https_request(self.headers)
        return _is_https_request(self.headers)

    def _clear_auth_cookies(self) -> list[str]:
        sec = self._is_secure()
        if AUTH_MODE == "password":
            return [auth.format_cookie(auth.SESSION_COOKIE, "", max_age=0, secure=sec)]
        if AUTH_MODE == "oidc" and oidc:
            return [
                oidc.format_set_cookie(oidc.OIDC_SESSION_COOKIE, "", max_age=0, secure=sec),
                oidc.format_set_cookie(oidc.OIDC_TRANSACTION_COOKIE, "", max_age=0, secure=sec),
            ]
        return []

    def _check_oidc_ready(self) -> bool:
        if AUTH_MODE != "oidc" or not OIDC_SERVICE or not oidc:
            return True
        try:
            OIDC_SERVICE.config.validate()
            return True
        except oidc.OidcConfigError as exc:
            self._send_json(503, {"error": str(exc)})
            return False

    def _handle_logout(self) -> None:
        if AUTH_MODE == "none":
            self._redirect("/", code=302)
            return
        if AUTH_MODE == "password":
            self._redirect("/login", code=302, cookies=self._clear_auth_cookies())
            return
        session = self._current_session()
        id_token_hint = str(session.get("id_token", "") or "") if session else ""
        logout_url = OIDC_SERVICE.build_logout_url(
            self.headers,
            id_token_hint=id_token_hint or None,
            target_path="/login",
        )
        self._redirect(logout_url or "/login", code=302, cookies=self._clear_auth_cookies())

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("Request body too large (max 5 MB).")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            # Always keep /healthz public
            if path == "/healthz":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "app": "paper-kite",
                        "mode": "PAPER_TRADING",
                        "provider": PROVIDER.name,
                        "auth_mode": AUTH_MODE,
                    },
                )
                return

            if not _is_host_allowed(self.headers):
                self._send_json(403, {"error": "Host not allowed"})
                return

            # Logout works in every auth mode (never 404s)
            if path == "/auth/logout":
                self._handle_logout()
                return

            # --- Password auth routes ---
            if AUTH_MODE == "password":
                if not PASSWORD_SERVICE or not PASSWORD_SERVICE.configured:
                    self._send_json(503, {"error": "PAPER_AUTH_MODE=password requires PAPER_PASSWORD to be set."})
                    return
                if path == "/login":
                    safe_next = _sanitize_next(qs.get("next", ["/"])[0])
                    if self._current_session():
                        self._redirect(safe_next, code=302)
                        return
                    err = qs.get("error", [""])[0].strip()
                    err_html = f'<div class="err">{html.escape(err)}</div>' if err else ""
                    body = _render_auth_page(
                        "Sign in",
                        f'<div class="sub">Enter your self-hosted dashboard password to continue.</div>'
                        f"{err_html}"
                        f'<form method="POST" action="/auth/password?next={quote(safe_next, safe="")}">'
                        f'<label for="pw">Password</label>'
                        f'<input id="pw" name="password" type="password" autocomplete="current-password" autofocus required />'
                        f'<button class="btn" type="submit">Sign in</button>'
                        f"</form>"
                        f'<div class="meta">Self-hosted · {html.escape(PROVIDER.label)}</div>',
                    )
                    self._send_html(200, body)
                    return

                if path != "/styles.css" and not self._current_session():
                    if path.startswith("/api/"):
                        self._send_json(401, {"error": "Authentication required"})
                    else:
                        next_target = self.path if self.path.startswith("/") else "/"
                        self._redirect(f"/login?next={quote(_sanitize_next(next_target), safe='')}", code=302)
                    return

            # --- Optional OIDC auth routes ---
            elif AUTH_MODE == "oidc" and OIDC_SERVICE and oidc:
                if not OIDC_SERVICE.is_host_allowed(self.headers):
                    self._send_json(403, {"error": "Host not allowed"})
                    return
                if not self._check_oidc_ready():
                    return

                if path == "/login":
                    raw_next = qs.get("next", ["/"])[0]
                    safe_next = oidc.sanitize_next_url(raw_next)
                    if self._current_session():
                        self._redirect(safe_next, code=302)
                        return
                    err = qs.get("error", [""])[0].strip()
                    err_html = f'<div class="err">{html.escape(err)}</div>' if err else ""
                    provider_name = html.escape(OIDC_SERVICE.config.provider_name)
                    login_href = f"/auth/login?next={quote(safe_next, safe='')}"
                    body = _render_auth_page(
                        "Sign in",
                        f'<div class="sub">Local paper-trading terminal. Sign in with SSO to continue.</div>'
                        f"{err_html}"
                        f'<a class="btn" href="{html.escape(login_href)}">Sign in with {provider_name}</a>'
                        f'<div class="meta">Self-hosted · {html.escape(PROVIDER.label)}</div>',
                    )
                    self._send_html(200, body)
                    return

                if path in ("/auth/login", "/auth/oidc/login"):
                    raw_next = qs.get("next", ["/"])[0]
                    auth_url, tx_cookie = OIDC_SERVICE.begin_login(self.headers, next_url=raw_next)
                    tx_header = oidc.format_set_cookie(
                        oidc.OIDC_TRANSACTION_COOKIE,
                        tx_cookie,
                        max_age=oidc.OIDC_TRANSACTION_TTL_SECONDS,
                        secure=self._is_secure(),
                    )
                    self._redirect(auth_url, code=302, cookies=[tx_header])
                    return

                if path == "/auth/oidc/callback":
                    if "error" in qs:
                        desc = qs.get("error_description", qs["error"])[0]
                        self._redirect(
                            f"/login?error={quote(str(desc), safe='')}",
                            code=302,
                            cookies=self._clear_auth_cookies(),
                        )
                        return
                    code = qs.get("code", [""])[0]
                    returned_state = qs.get("state", [""])[0]
                    tx_cookie = self._cookies().get(oidc.OIDC_TRANSACTION_COOKIE)
                    try:
                        identity, next_url = OIDC_SERVICE.complete_login(
                            code=code,
                            returned_state=returned_state,
                            cookie_value=tx_cookie,
                        )
                        OIDC_SERVICE.authorize_identity(identity)
                    except oidc.OidcAuthorizationError as exc:
                        body = _render_auth_page(
                            "Access denied",
                            f'<div class="sub">Sign-in succeeded, but access was denied.</div>'
                            f'<div class="err">{html.escape(str(exc))}</div>'
                            f'<a class="btn" href="/login">Back to sign in</a>',
                        )
                        self._send_html(403, body, cookies=self._clear_auth_cookies())
                        return
                    except oidc.OidcError as exc:
                        self._redirect(
                            f"/login?error={quote(str(exc), safe='')}",
                            code=302,
                            cookies=self._clear_auth_cookies(),
                        )
                        return

                    session_cookie, ttl = OIDC_SERVICE.create_session_cookie(identity)
                    sec = self._is_secure()
                    cookies = [
                        oidc.format_set_cookie(oidc.OIDC_SESSION_COOKIE, session_cookie, max_age=ttl, secure=sec),
                        oidc.format_set_cookie(oidc.OIDC_TRANSACTION_COOKIE, "", max_age=0, secure=sec),
                    ]
                    self._redirect(next_url, code=302, cookies=cookies)
                    return

                if path != "/styles.css" and not self._current_session():
                    if path.startswith("/api/"):
                        self._send_json(401, {"error": "Authentication required"})
                    else:
                        next_target = self.path if self.path.startswith("/") else "/"
                        self._redirect(f"/login?next={quote(oidc.sanitize_next_url(next_target), safe='')}", code=302)
                    return

            if path == "/api/me":
                session = self._current_session()
                with _lock:
                    ledger = paper.load_ledger()
                profile = ledger.get("profile") if isinstance(ledger.get("profile"), dict) else {}
                profile_name = str(profile.get("name") or "").strip()
                if not session:
                    self._send_json(
                        200,
                        {
                            "authenticated": False,
                            "auth_mode": AUTH_MODE,
                            "oidc_enabled": AUTH_MODE == "oidc",
                            "provider": PROVIDER.label,
                            "name": profile_name or "Local Trader",
                            "experience": str(profile.get("experience") or ""),
                            "email": "",
                            "groups": [],
                            "exp": None,
                        },
                    )
                    return
                if AUTH_MODE == "password":
                    self._send_json(
                        200,
                        {
                            "authenticated": True,
                            "auth_mode": "password",
                            "oidc_enabled": False,
                            "provider": "Password Login",
                            "name": str(session.get("name") or profile_name or "Trader"),
                            "experience": str(profile.get("experience") or ""),
                            "email": "",
                            "groups": [],
                            "exp": session.get("exp"),
                        },
                    )
                    return
                self._send_json(
                    200,
                    {
                        "authenticated": True,
                        "auth_mode": "oidc",
                        "oidc_enabled": True,
                        "provider": OIDC_SERVICE.config.provider_name if OIDC_SERVICE else "OIDC",
                        "name": str(session.get("name") or session.get("email") or "User"),
                        "email": str(session.get("email") or ""),
                        "groups": list(session.get("groups") or []),
                        "exp": session.get("exp"),
                    },
                )
                return
            if path == "/api/doctor":
                checks = doctor.run_diagnostics(check_port_free=False, network_probe=True)
                has_fail = any(c["status"] == doctor.STATUS_FAIL for c in checks)
                self._send_json(200, {"ok": not has_fail, "provider": PROVIDER.info(), "checks": checks})
                return
            if path == "/api/state":
                self._send_json(200, build_state_payload())
                return
            if path == "/api/quotes":
                raw_syms = qs.get("symbols", [""])[0]
                syms = [s for s in raw_syms.split(",") if s.strip()]
                self._send_json(200, get_quotes_cached(syms))
                return
            if path == "/api/candles":
                sym = qs.get("symbol", ["NSE:NIFTYBEES"])[0]
                interval = qs.get("interval", ["day"])[0]
                candles = get_candles_cached(sym, interval)
                self._send_json(
                    200,
                    {"symbol": paper.normalize_symbol(sym), "interval": interval, "candles": candles},
                )
                return
            if path == "/api/backup":
                with _lock:
                    ledger = paper.load_ledger()
                self._send_json(
                    200,
                    ledger,
                    extra_headers={"Content-Disposition": 'attachment; filename="paper-kite-backup.json"'},
                )
                return
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})
            return

        # Static files
        if path == "/":
            file_path = WEB_DIR / "index.html"
        else:
            file_path = (WEB_DIR / path.lstrip("/")).resolve()
            if not str(file_path).startswith(str(WEB_DIR.resolve())):
                self._send_json(403, {"error": "Forbidden"})
                return
        if not file_path.exists() or not file_path.is_file():
            self._send_json(404, {"error": "Not found"})
            return
        ctype, _ = mimetypes.guess_type(str(file_path))
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        global AUTH_MODE, PASSWORD_SERVICE
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if not _is_host_allowed(self.headers):
                self._send_json(403, {"error": "Host not allowed"})
                return
            if not _is_origin_allowed(self.headers):
                self._send_json(403, {"error": "Origin not allowed"})
                return

            if path == "/auth/logout":
                self._handle_logout()
                return

            # Password login form submission
            if AUTH_MODE == "password" and path == "/auth/password":
                if not PASSWORD_SERVICE or not PASSWORD_SERVICE.configured:
                    self._send_json(503, {"error": "Password auth is not configured."})
                    return
                safe_next = _sanitize_next(qs.get("next", ["/"])[0])
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(min(length, 4096)).decode("utf-8", errors="replace")
                form = parse_qs(raw)
                candidate = form.get("password", [""])[0]
                if not PASSWORD_SERVICE.verify_password(candidate):
                    self._redirect(
                        f"/login?next={quote(safe_next, safe='')}&error={quote('Incorrect password.', safe='')}",
                        code=302,
                    )
                    return
                token, ttl = PASSWORD_SERVICE.create_session_cookie(PASSWORD_SERVICE.username)
                cookie = auth.format_cookie(auth.SESSION_COOKIE, token, max_age=ttl, secure=self._is_secure())
                self._redirect(safe_next, code=302, cookies=[cookie])
                return

            if AUTH_MODE == "password":
                if not self._current_session():
                    self._send_json(401, {"error": "Authentication required"})
                    return
            elif AUTH_MODE == "oidc" and OIDC_SERVICE:
                if not OIDC_SERVICE.is_origin_allowed(self.headers):
                    self._send_json(403, {"error": "Origin not allowed"})
                    return
                if not self._check_oidc_ready():
                    return
                if not self._current_session():
                    self._send_json(401, {"error": "Authentication required"})
                    return

            body = self._read_json()
            if path == "/api/charges":
                sym = paper.normalize_symbol(str(body.get("symbol", "")))
                side = str(body.get("side", "BUY")).upper()
                qty = int(body.get("qty", 1))
                price = float(body.get("price", 0))
                if qty <= 0 or price <= 0:
                    raise ValueError("qty and price must be positive.")
                detail = PROVIDER.fetch_charges(sym, side, qty, price)
                self._send_json(200, {"charges": detail})
                return
            if path == "/api/order":
                result = execute_paper_order(body)
                self._send_json(200, result)
                return
            if path == "/api/watchlist":
                action = str(body.get("action", "add")).lower()
                sym = paper.normalize_symbol(str(body.get("symbol", "")))
                if action == "add":
                    quotes = get_quotes_cached([sym])
                    if sym not in quotes:
                        raise ValueError(f"Symbol {sym} not found via {PROVIDER.label}.")
                    with _lock:
                        ledger = paper.load_ledger()
                        wl = ensure_watchlist(ledger)
                        if sym not in wl:
                            wl.append(sym)
                            paper.save_ledger(ledger)
                elif action == "remove":
                    with _lock:
                        ledger = paper.load_ledger()
                        wl = ensure_watchlist(ledger)
                        ledger["watchlist"] = [s for s in wl if s != sym]
                        paper.save_ledger(ledger)
                else:
                    raise ValueError("action must be add or remove")
                self._send_json(200, {"ok": True, "symbol": sym})
                return
            if path == "/api/reset":
                cash = float(body.get("cash", paper.DEFAULT_CASH))
                if cash <= 0:
                    raise ValueError("Starting cash must be positive.")
                with _lock:
                    old = paper.load_ledger()
                    wl = ensure_watchlist(old)
                    fresh = paper.default_ledger(cash)
                    fresh["watchlist"] = wl
                    paper.save_ledger(fresh)
                self._send_json(200, {"ok": True, "cash": round(cash, 2)})
                return
            if path == "/api/backup/restore":
                restored = _validate_backup_ledger(body)
                with _lock:
                    paper.save_ledger(restored)
                self._send_json(200, {"ok": True, "trades": len(restored.get("trades", []))})
                return
            if path == "/api/setup/complete":
                name = str(body.get("name") or "").strip()[:60]
                experience = str(body.get("experience") or "beginner").strip().lower()
                if experience not in ("beginner", "intermediate", "experienced"):
                    experience = "beginner"
                raw_symbols = body.get("watchlist")
                clean_watchlist: list[str] = []
                if isinstance(raw_symbols, list):
                    for s in raw_symbols:
                        try:
                            norm = paper.normalize_symbol(str(s))
                        except ValueError:
                            continue
                        if norm not in clean_watchlist:
                            clean_watchlist.append(norm)

                starting_cash = body.get("starting_cash")
                with _lock:
                    ledger = paper.load_ledger()
                    if starting_cash is not None and not ledger.get("trades"):
                        cash_val = float(starting_cash)
                        if cash_val >= 1000:
                            ledger = paper.default_ledger(cash_val)
                    if clean_watchlist:
                        ledger["watchlist"] = clean_watchlist
                    ledger["profile"] = {
                        "name": name or "Trader",
                        "experience": experience,
                        "onboarded": True,
                        "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    }
                    paper.save_ledger(ledger)

                cookies: list[str] = []
                auth_updated = False
                enable_pw = bool(body.get("enable_password", False))
                pw = str(body.get("password") or "").strip()
                username = str(body.get("username") or name or "Trader").strip()[:40]
                if enable_pw:
                    if len(pw) < 6:
                        raise ValueError("Password must be at least 6 characters.")
                    import secrets as _secrets

                    session_secret = _secrets.token_hex(24)
                    # Only write .env if explicitly requested or local config dir is writable
                    setup_wizard.write_env_config(
                        host=HOST,
                        port=PORT,
                        data_dir=str(paper.LEDGER_PATH.parent),
                        provider=PROVIDER.name,
                        auth_mode="password",
                        password=pw,
                        session_secret=session_secret,
                    )
                    os.environ["PAPER_AUTH_MODE"] = "password"
                    os.environ["PAPER_USERNAME"] = username
                    os.environ["PAPER_PASSWORD"] = pw
                    os.environ["PAPER_SESSION_SECRET"] = session_secret
                    # Append username to .env for restarts
                    with setup_wizard.ENV_PATH.open("a", encoding="utf-8") as ef:
                        ef.write(f"PAPER_USERNAME={username}\n")
                    AUTH_MODE = "password"
                    PASSWORD_SERVICE = auth.PasswordAuthService(pw, secret=session_secret, username=username)
                    token, ttl = PASSWORD_SERVICE.create_session_cookie(username)
                    cookies.append(auth.format_cookie(auth.SESSION_COOKIE, token, max_age=ttl, secure=self._is_secure()))
                    auth_updated = True

                self._send_json(
                    200,
                    {
                        "ok": True,
                        "auth_mode": AUTH_MODE,
                        "auth_updated": auth_updated,
                        "profile": ledger["profile"],
                        "watchlist_count": len(ledger.get("watchlist", [])),
                    },
                    cookies=cookies or None,
                )
                return
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(404, {"error": "Not found"})


def main() -> None:
    if HOST in ("0.0.0.0", "::") and AUTH_MODE == "none":
        print(
            "WARNING: Listening on all interfaces with PAPER_AUTH_MODE=none. "
            "Set PAPER_AUTH_MODE=password and PAPER_PASSWORD for LAN/cloud hosting.",
            file=sys.stderr,
        )
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as exc:
        if getattr(exc, "errno", None) in (48, 98):  # EADDRINUSE on macOS / Linux
            print(
                f"[FAIL] Port {PORT} is already in use on {HOST}.\n"
                f"       Stop the other process or run: PAPER_PORT={PORT + 1} python server.py",
                file=sys.stderr,
            )
            sys.exit(1)
        raise

    def _shutdown(signum: int, _frame: Any) -> None:
        print("\nShutting down cleanly...")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print(f"paper-kite running at http://{HOST}:{PORT}")
    print(f"Data source: {PROVIDER.label} | Auth: {AUTH_MODE} | Ledger: {paper.LEDGER_PATH}")
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
