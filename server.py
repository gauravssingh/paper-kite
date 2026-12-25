#!/usr/bin/env python3
"""Local web server for the Kite Paper Trading Dashboard.

SAFETY: Reuses read-only `kite` CLI calls from `paper.py` plus `kite historical candles`.
It NEVER calls any live order, GTT, alert, or mutual-fund write command.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import oidc
import paper

ROOT = Path(__file__).parent
WEB_DIR = ROOT / "web"
HOST = os.environ.get("PAPER_HOST", "127.0.0.1")
PORT = int(os.environ.get("PAPER_PORT", "8795"))

oidc.load_env_file()
OIDC_SERVICE = oidc.OidcService(oidc.OidcConfig.from_env())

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
_token_cache: dict[str, int] = {}

QUOTE_TTL = 3.0
CANDLE_TTL = 60.0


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
        fetched = paper.fetch_quotes(missing)
        for s, q in fetched.items():
            if isinstance(q, dict):
                _quote_cache[s] = (now, q)
                out[s] = q
                tok = q.get("instrument_token")
                if tok:
                    _token_cache[s] = int(tok)
    return out


def get_instrument_token(symbol: str) -> int:
    norm = paper.normalize_symbol(symbol)
    if norm in _token_cache:
        return _token_cache[norm]
    quotes = get_quotes_cached([norm])
    q = quotes.get(norm)
    if not q or not q.get("instrument_token"):
        raise ValueError(f"Could not find instrument token for {norm}")
    tok = int(q["instrument_token"])
    _token_cache[norm] = tok
    return tok


def get_candles_cached(symbol: str, interval: str) -> list[dict[str, Any]]:
    norm = paper.normalize_symbol(symbol)
    if interval not in INTERVAL_DAYS:
        interval = "day"
    key = (norm, interval)
    now = time.time()
    cached = _candle_cache.get(key)
    if cached and (now - cached[0]) < CANDLE_TTL:
        return cached[1]

    token = get_instrument_token(norm)
    end_dt = dt.datetime.now()
    start_dt = end_dt - dt.timedelta(days=INTERVAL_DAYS[interval])
    raw = paper.run_kite_json(
        [
            "historical",
            "candles",
            "--instrument-token",
            str(token),
            "--interval",
            interval,
            "--from",
            start_dt.strftime("%Y-%m-%d 09:00:00"),
            "--to",
            end_dt.strftime("%Y-%m-%d 16:00:00"),
        ]
    )
    candles_raw = raw.get("candles", []) if isinstance(raw, dict) else []
    parsed: list[dict[str, Any]] = []
    seen_times: set[Any] = set()
    for row in candles_raw:
        if len(row) < 6:
            continue
        ts_str, o, h, l, c, vol = row[:6]
        if interval == "day":
            t_val: Any = str(ts_str)[:10]
        else:
            parsed_dt = dt.datetime.strptime(str(ts_str), "%Y-%m-%dT%H:%M:%S%z")
            t_val = int(parsed_dt.timestamp())
        if t_val in seen_times:
            continue
        seen_times.add(t_val)
        parsed.append(
            {
                "time": t_val,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(vol),
            }
        )
    parsed.sort(key=lambda x: x["time"])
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

    return {
        "mode": "PAPER_TRADING",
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
            raise ValueError(f"Could not fetch live LTP for {sym}.")
        price = float(q["last_price"])
        price_source = "kite_ltp"

    charges_detail = paper.fetch_charges(sym, side, qty, price)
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

    def _send_json(self, code: int, obj: Any, *, cookies: list[str] | None = None) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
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
        return oidc.parse_cookies(self.headers.get("Cookie"))

    def _current_session(self) -> dict[str, Any] | None:
        return OIDC_SERVICE.verify_session_cookie(self._cookies().get(oidc.OIDC_SESSION_COOKIE))

    def _is_secure(self) -> bool:
        return OIDC_SERVICE.is_https_request(self.headers)

    def _clear_auth_cookies(self) -> list[str]:
        sec = self._is_secure()
        return [
            oidc.format_set_cookie(oidc.OIDC_SESSION_COOKIE, "", max_age=0, secure=sec),
            oidc.format_set_cookie(oidc.OIDC_TRANSACTION_COOKIE, "", max_age=0, secure=sec),
        ]

    def _check_oidc_ready(self) -> bool:
        if not OIDC_SERVICE.config.enabled:
            return True
        try:
            OIDC_SERVICE.config.validate()
            return True
        except oidc.OidcConfigError as exc:
            self._send_json(503, {"error": str(exc)})
            return False

    def _handle_logout(self) -> None:
        session = self._current_session()
        id_token_hint = str(session.get("id_token", "") or "") if session else ""
        logout_url = OIDC_SERVICE.build_logout_url(
            self.headers,
            id_token_hint=id_token_hint or None,
            target_path="/login",
        )
        target = logout_url or "/login"
        self._redirect(target, code=302, cookies=self._clear_auth_cookies())

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            # Always keep /healthz public
            if path == "/healthz":
                self._send_json(200, {"ok": True, "app": "paper-kite", "mode": "PAPER_TRADING"})
                return

            if OIDC_SERVICE.config.enabled:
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
                    provider = html.escape(OIDC_SERVICE.config.provider_name)
                    login_href = f"/auth/login?next={quote(safe_next, safe='')}"
                    body = _render_auth_page(
                        "Sign in",
                        f'<div class="sub">Local paper-trading terminal. Sign in with passkey SSO to continue.</div>'
                        f'{err_html}'
                        f'<a class="btn" href="{html.escape(login_href)}">Sign in with {provider}</a>'
                        f'<div class="meta">Loopback / LAN only · Read-only Kite data</div>',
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
                        self._redirect(f"/login?error={quote(str(desc), safe='')}", code=302, cookies=self._clear_auth_cookies())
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

                if path == "/auth/logout":
                    self._handle_logout()
                    return

                # Public static CSS for styling; everything else requires a session.
                if path != "/styles.css" and not self._current_session():
                    if path.startswith("/api/"):
                        self._send_json(401, {"error": "Authentication required"})
                    else:
                        next_target = self.path if self.path.startswith("/") else "/"
                        self._redirect(f"/login?next={quote(oidc.sanitize_next_url(next_target), safe='')}", code=302)
                    return

            if path == "/api/me":
                session = self._current_session()
                if not session:
                    self._send_json(
                        200,
                        {
                            "authenticated": False,
                            "oidc_enabled": OIDC_SERVICE.config.enabled,
                            "provider": OIDC_SERVICE.config.provider_name,
                            "name": "Local User",
                            "email": "",
                            "groups": [],
                            "exp": None,
                        },
                    )
                    return
                self._send_json(
                    200,
                    {
                        "authenticated": True,
                        "oidc_enabled": OIDC_SERVICE.config.enabled,
                        "provider": OIDC_SERVICE.config.provider_name,
                        "name": str(session.get("name") or session.get("email") or "User"),
                        "email": str(session.get("email") or ""),
                        "groups": list(session.get("groups") or []),
                        "exp": session.get("exp"),
                    },
                )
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
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if OIDC_SERVICE.config.enabled:
                if not OIDC_SERVICE.is_host_allowed(self.headers):
                    self._send_json(403, {"error": "Host not allowed"})
                    return
                if not OIDC_SERVICE.is_origin_allowed(self.headers):
                    self._send_json(403, {"error": "Origin not allowed"})
                    return
                if not self._check_oidc_ready():
                    return
                if path == "/auth/logout":
                    self._handle_logout()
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
                detail = paper.fetch_charges(sym, side, qty, price)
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
                        raise ValueError(f"Symbol {sym} not found on Kite.")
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
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(404, {"error": "Not found"})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Kite Paper Trading UI running at http://{HOST}:{PORT}")
    print(f"Ledger: {paper.LEDGER_PATH} (read-only Kite CLI data — no live orders)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
