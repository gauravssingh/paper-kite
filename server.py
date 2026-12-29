#!/usr/bin/env python3
"""Self-hosted web server for the paper-kite Virtual Trading Dashboard.

Supports pluggable market data (`auto`, `yahoo`, `demo`, or read-only `kite` CLI)
and simple auth modes (`none`, `password`, or optional `oidc`).

SAFETY: When using the `kite` provider, it ONLY invokes read-only `kite`
subcommands (`market quote`, `market ltp`, `historical candles`, `margins charges`).
It NEVER places real orders, GTTs, or alerts.
"""

from __future__ import annotations

import csv
import datetime as dt
import html
import io
import json
import math
import mimetypes
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import requests

import auth
import coach
import config
import doctor
import kite_connect
import paper
import providers
import setup_wizard

config.load_all_env()

ROOT = Path(__file__).parent
WEB_DIR = ROOT / "web"
HOST = os.environ.get("PAPER_HOST", "127.0.0.1")
PORT = int(os.environ.get("PAPER_PORT", "8795"))
SERVER_STARTED_AT = time.time()
AUTH_MODE = config.resolve_auth_mode()
ALLOWED_HOSTS = {
    h.strip().lower() for h in os.environ.get("PAPER_ALLOWED_HOSTS", "").split(",") if h.strip()
}

MCP_ENV_FILE = Path(os.environ.get("PAPER_KITE_MCP_ENV_FILE", str(Path.home() / ".config" / "paper-kite" / "mcp.env")))
COACH_ENV_FILE = Path(os.environ.get("PAPER_KITE_COACH_ENV_FILE", str(Path.home() / ".config" / "paper-kite" / "coach.env")))
MCP_LAUNCHD_LABEL = os.environ.get("PAPER_KITE_MCP_LAUNCHD_LABEL", "")
WEB_LAUNCHD_LABEL = os.environ.get("PAPER_KITE_WEB_LAUNCHD_LABEL", "")
MCP_LOCAL_URL = os.environ.get("PAPER_KITE_MCP_URL", "http://127.0.0.1:8796")
MCP_LOG_OUT = Path.home() / "Library" / "Logs" / "paper-kite-mcp.log"
MCP_LOG_ERR = Path.home() / "Library" / "Logs" / "paper-kite-mcp.err.log"
WEB_LOG_OUT = Path.home() / "Library" / "Logs" / "paper-kite.log"
WEB_LOG_ERR = Path.home() / "Library" / "Logs" / "paper-kite.err.log"

mimetypes.add_type("application/manifest+json", ".webmanifest")

PUBLIC_STATIC_PATHS = frozenset(
    {
        "/styles.css",
        "/manifest.webmanifest",
        "/icons/icon-192.png",
        "/icons/icon-512.png",
        "/icons/apple-touch-icon.png",
        "/apple-touch-icon.png",
    }
)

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

_kite_status: dict[str, Any] = {
    "ok": True,
    "auth_expired": False,
    "message": "",
    "reauth_cmd": "kite auth login",
    "checked_at": "",
}


def _set_kite_status(ok: bool, *, auth_expired: bool = False, message: str = "") -> None:
    _kite_status.update(
        {
            "ok": ok,
            "auth_expired": auth_expired,
            "message": message,
            "reauth_cmd": "kite auth login",
            "checked_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
    )


def get_kite_status() -> dict[str, Any]:
    return dict(_kite_status)


def search_instruments(query: str, limit: int = 12) -> list[dict[str, Any]]:
    """Offline instrument search using the local `kite` CLI instrument cache.

    Filters to cash-segment NSE/BSE EQ instruments (supported for CNC paper trades).
    """
    q = (query or "").strip()
    if len(q) < 1:
        return []
    safe_limit = max(1, min(int(limit or 12), 25))
    raw_limit = max(safe_limit * 8, 80)
    try:
        proc = subprocess.run(
            ["kite", "--json", "market", "search", q, "--limit", str(raw_limit)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except FileNotFoundError as exc:
        raise paper.KiteCLIError("error: `kite` CLI not found on PATH.") from exc
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        if paper.is_kite_auth_error(msg):
            raise paper.KiteAuthError(msg)
        raise paper.KiteCLIError(msg or "Instrument search failed.")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise paper.KiteCLIError(f"Could not parse search results: {exc}") from exc

    q_up = q.upper()
    if ":" in q_up:
        ex_filter, sym_q = q_up.split(":", 1)
    else:
        ex_filter, sym_q = "", q_up

    matches = data.get("matches") if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in matches or []:
        if not isinstance(item, dict):
            continue
        ex = str(item.get("exchange") or "").upper()
        ts = str(item.get("tradingsymbol") or "").upper()
        itype = str(item.get("instrument_type") or "").upper()
        if ex not in ("NSE", "BSE") or itype != "EQ" or not ts:
            continue
        if ex_filter and ex != ex_filter:
            continue
        full = f"{ex}:{ts}"
        if full in seen:
            continue
        seen.add(full)
        results.append(
            {
                "symbol": full,
                "exchange": ex,
                "tradingsymbol": ts,
                "name": str(item.get("name") or "").strip(),
                "instrument_type": itype,
            }
        )

    results.sort(
        key=lambda r: (
            0 if r["tradingsymbol"] == sym_q else (1 if r["tradingsymbol"].startswith(sym_q) else 2),
            0 if r["exchange"] == "NSE" else 1,
            len(r["tradingsymbol"]),
            r["tradingsymbol"],
        )
    )
    return results[:safe_limit]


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
        try:
            fetched = PROVIDER.fetch_quotes(missing)
        except paper.KiteAuthError as exc:
            _set_kite_status(False, auth_expired=True, message=str(exc))
            raise
        except paper.KiteCLIError as exc:
            _set_kite_status(False, auth_expired=False, message=str(exc))
            raise
        _set_kite_status(True)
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


IST_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))
BENCHMARK_SYMBOL = "NSE:NIFTYBEES"
BENCHMARK_TTL = 300.0
_benchmark_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def get_market_status(now_utc: dt.datetime | None = None) -> dict[str, Any]:
    """Return NSE/BSE cash-market session status in IST."""
    now = (now_utc or dt.datetime.now(dt.timezone.utc)).astimezone(IST_TZ)
    weekday = now.weekday()  # 0=Mon .. 6=Sun
    hhmm = now.hour * 60 + now.minute
    if weekday >= 5:
        status, label = "CLOSED", "Closed (Weekend)"
    elif 9 * 60 <= hhmm < 9 * 60 + 15:
        status, label = "PRE-OPEN", "Pre-Open"
    elif 9 * 60 + 15 <= hhmm < 15 * 60 + 30:
        status, label = "OPEN", "Market Open"
    else:
        status, label = "CLOSED", "Closed (Last Close)"
    return {
        "status": status,
        "label": label,
        "ist_time": now.strftime("%Y-%m-%d %H:%M IST"),
    }


def _normalize_tag(raw: Any) -> str:
    tag = str(raw or "").strip().lower()
    if not tag:
        return ""
    # Keep concise alphanumeric/hyphen/underscore tags
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in tag)
    return cleaned.strip("-_")[:24]


def _should_trigger_pending(order: dict[str, Any], ltp: float) -> bool:
    if ltp <= 0:
        return False
    target = float(order.get("price", 0) or 0)
    if target <= 0:
        return False
    otype = str(order.get("order_type", "LIMIT")).upper()
    side = str(order.get("side", "BUY")).upper()
    if otype == "LIMIT":
        return (ltp <= target) if side == "BUY" else (ltp >= target)
    if otype == "SL":
        return (ltp >= target) if side == "BUY" else (ltp <= target)
    return False


def _record_daily_snapshot(ledger: dict[str, Any], cash: float, holdings_value: float, invested: float) -> bool:
    """Append or update today's (IST) portfolio equity snapshot in ledger."""
    today = dt.datetime.now(IST_TZ).strftime("%Y-%m-%d")
    equity = round(cash + holdings_value, 2)
    snap = {
        "date": today,
        "equity": equity,
        "cash": round(cash, 2),
        "holdings_value": round(holdings_value, 2),
        "invested": round(invested, 2),
    }
    snaps = ledger.setdefault("snapshots", [])
    if not isinstance(snaps, list):
        snaps = []
        ledger["snapshots"] = snaps
    if snaps and snaps[-1].get("date") == today:
        prev = snaps[-1]
        if (
            abs(float(prev.get("equity", 0)) - equity) < 0.01
            and abs(float(prev.get("cash", 0)) - snap["cash"]) < 0.01
            and abs(float(prev.get("invested", 0)) - snap["invested"]) < 0.01
        ):
            return False
        snaps[-1] = snap
        return True
    snaps.append(snap)
    if len(snaps) > 365:
        del snaps[:-365]
    return True


def build_symbol_breakdown(
    trades: list[dict[str, Any]],
    holdings_list: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_sym: dict[str, dict[str, Any]] = {}

    def ensure(sym: str) -> dict[str, Any]:
        return by_sym.setdefault(
            sym,
            {
                "symbol": sym,
                "buys": 0,
                "sells": 0,
                "bought_qty": 0,
                "sold_qty": 0,
                "open_qty": 0,
                "turnover": 0.0,
                "charges": 0.0,
                "stt": 0.0,
                "realized_pnl": 0.0,
                "unrealized_pnl": 0.0,
            },
        )

    for t in trades:
        sym = str(t.get("symbol", "")).upper()
        if not sym:
            continue
        row = ensure(sym)
        side = str(t.get("side", "")).upper()
        qty = int(t.get("qty", 0) or 0)
        gross = float(t.get("gross", qty * float(t.get("price", 0) or 0)) or 0.0)
        row["turnover"] += gross
        row["charges"] += float(t.get("charges", 0.0) or 0.0)
        row["stt"] += float(t.get("stt", 0.0) or 0.0)
        if side == "BUY":
            row["buys"] += 1
            row["bought_qty"] += qty
        elif side == "SELL":
            row["sells"] += 1
            row["sold_qty"] += qty
            row["realized_pnl"] += float(t.get("realized_pnl", 0.0) or 0.0)

    for h in holdings_list:
        sym = str(h.get("symbol", "")).upper()
        if not sym:
            continue
        row = ensure(sym)
        row["open_qty"] = int(h.get("qty", 0) or 0)
        row["unrealized_pnl"] = float(h.get("pnl", 0.0) or 0.0)

    out: list[dict[str, Any]] = []
    for sym, r in by_sym.items():
        net_pnl = r["realized_pnl"] + r["unrealized_pnl"]
        fee_drag = (r["charges"] / r["turnover"] * 100.0) if r["turnover"] > 0 else 0.0
        out.append(
            {
                "symbol": sym,
                "trades": r["buys"] + r["sells"],
                "buys": r["buys"],
                "sells": r["sells"],
                "open_qty": r["open_qty"],
                "charges": round(r["charges"], 2),
                "stt": round(r["stt"], 2),
                "realized_pnl": round(r["realized_pnl"], 2),
                "unrealized_pnl": round(r["unrealized_pnl"], 2),
                "net_pnl": round(net_pnl, 2),
                "fee_drag_pct": round(fee_drag, 3),
            }
        )
    out.sort(key=lambda x: (-abs(x["net_pnl"]), -x["charges"], x["symbol"]))
    return out


def build_benchmark_payload(symbol: str = BENCHMARK_SYMBOL) -> dict[str, Any]:
    sym = paper.normalize_symbol(symbol or BENCHMARK_SYMBOL)
    now = time.time()
    cached = _benchmark_cache.get(sym)
    if cached and (now - cached[0]) < BENCHMARK_TTL:
        return cached[1]

    with _lock:
        ledger = paper.load_ledger()
        starting_cash = float(ledger.get("starting_cash", paper.DEFAULT_CASH))
        cash = float(ledger.get("cash", starting_cash))
        holdings = dict(ledger.get("holdings", {}))
        trades = list(ledger.get("trades", []))
        snaps = list(ledger.get("snapshots", []))
        created_at = str(ledger.get("created_at", ""))[:10]

    # Determine start date (earliest trade or snapshot or account creation)
    candidates: list[str] = []
    if created_at and len(created_at) == 10:
        candidates.append(created_at)
    if snaps and snaps[0].get("date"):
        candidates.append(str(snaps[0]["date"])[:10])
    if trades and trades[0].get("timestamp"):
        candidates.append(str(trades[0]["timestamp"])[:10])
    start_date = min(candidates) if candidates else dt.datetime.now(IST_TZ).strftime("%Y-%m-%d")

    # Portfolio return from latest snapshot or live quote fallback
    if snaps:
        portfolio_equity = float(snaps[-1].get("equity", starting_cash))
    else:
        portfolio_equity = cash + sum(float(p["qty"]) * float(p["avg_price"]) for p in holdings.values())
    portfolio_pct = ((portfolio_equity - starting_cash) / starting_cash * 100.0) if starting_cash else 0.0

    bench_start = 0.0
    bench_end = 0.0
    bench_pct = 0.0
    bench_start_date = start_date
    bench_end_date = ""
    error_msg = ""
    series: list[dict[str, Any]] = []

    try:
        candles = get_candles_cached(sym, "day")
        if candles:
            eligible = [c for c in candles if str(c["time"]) >= start_date]
            if not eligible:
                eligible = candles[-2:] if len(candles) >= 2 else candles[-1:]
            bench_start = float(eligible[0]["close"])
            bench_start_date = str(eligible[0]["time"])
            bench_end = float(eligible[-1]["close"])
            bench_end_date = str(eligible[-1]["time"])
            if bench_start > 0:
                bench_pct = (bench_end - bench_start) / bench_start * 100.0
                series = [
                    {
                        "date": str(c["time"]),
                        "bench_equity": round(starting_cash * (float(c["close"]) / bench_start), 2),
                        "bench_pct": round(((float(c["close"]) - bench_start) / bench_start) * 100.0, 2),
                    }
                    for c in eligible
                ]
    except paper.KiteCLIError as exc:
        error_msg = str(exc)

    payload = {
        "symbol": sym,
        "start_date": bench_start_date,
        "end_date": bench_end_date,
        "portfolio_pct": round(portfolio_pct, 2),
        "benchmark_pct": round(bench_pct, 2),
        "alpha_pct": round(portfolio_pct - bench_pct, 2),
        "benchmark_start": round(bench_start, 2),
        "benchmark_end": round(bench_end, 2),
        "series": series,
        "error": error_msg,
    }
    _benchmark_cache[sym] = (now, payload)
    return payload


def _build_holdings_csv() -> str:
    state = build_state_payload()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["symbol", "qty", "avg_price", "ltp", "invested", "current_value", "pnl", "pnl_pct"])
    for h in state["holdings"]:
        w.writerow([h["symbol"], h["qty"], h["avg_price"], h["ltp"], h["invested"], h["current_value"], h["pnl"], h["pnl_pct"]])
    return buf.getvalue()


def _build_trades_csv() -> str:
    with _lock:
        ledger = paper.load_ledger()
        trades = list(ledger.get("trades", []))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "timestamp", "side", "product", "symbol", "qty", "price", "price_source", "gross", "charges", "stt", "net", "realized_pnl", "tag", "note"])
    for t in trades:
        w.writerow([
            t.get("id", ""),
            t.get("timestamp", ""),
            t.get("side", ""),
            t.get("product", "CNC"),
            t.get("symbol", ""),
            t.get("qty", 0),
            t.get("price", 0),
            t.get("price_source", ""),
            t.get("gross", 0),
            t.get("charges", 0),
            t.get("stt", 0),
            t.get("net", 0),
            t.get("realized_pnl", 0),
            t.get("tag", ""),
            t.get("note", ""),
        ])
    return buf.getvalue()


def process_pending_orders(quotes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Atomically claim and evaluate open LIMIT/SL pending orders against quotes.

    Uses an explicit state transition (OPEN -> PROCESSING -> FILLED / OPEN / REJECTED)
    under _lock so concurrent requests can never double-fill the same pending order.
    """
    if not quotes:
        return []

    claimed: list[tuple[dict[str, Any], float]] = []
    with _lock:
        ledger = paper.load_ledger()
        pending = list(ledger.get("pending_orders", []))
        if not pending:
            return []
        changed = False
        for order in pending:
            if order.get("status", "OPEN") != "OPEN":
                continue
            sym = paper.normalize_symbol(str(order.get("symbol", "")))
            q = quotes.get(sym)
            ltp = float(q.get("last_price", 0.0) or 0.0) if q else 0.0
            if _should_trigger_pending(order, ltp):
                order["status"] = "PROCESSING"
                claimed.append((dict(order), ltp))
                changed = True
        if changed:
            ledger["pending_orders"] = pending
            paper.save_ledger(ledger)

    filled: list[dict[str, Any]] = []
    for order, ltp in claimed:
        try:
            res = execute_paper_order(
                {
                    "symbol": order["symbol"],
                    "side": order["side"],
                    "qty": order["qty"],
                    "order_type": "LIMIT_SIM",
                    "price": ltp,
                    "note": f"[Auto-filled {order['order_type']} #{order['id']} @ {order['price']}] {order.get('note', '')}".strip(),
                    "tag": order.get("tag", ""),
                    "_price_source": f"{order['order_type'].lower()}_trigger",
                }
            )
            filled.append(res["trade"])
            with _lock:
                ledger = paper.load_ledger()
                ledger["pending_orders"] = [
                    o for o in ledger.get("pending_orders", []) if o.get("id") != order["id"]
                ]
                paper.save_ledger(ledger)
        except Exception as exc:
            # Release claim back to OPEN on retryable cash/holdings errors so later ticks can retry.
            with _lock:
                ledger = paper.load_ledger()
                for o in ledger.get("pending_orders", []):
                    if o.get("id") == order["id"] and o.get("status") == "PROCESSING":
                        o["status"] = "OPEN"
                        o["last_error"] = str(exc)[:200]
                        break
                paper.save_ledger(ledger)
    return filled


def get_coach_config(ledger: dict[str, Any] | None = None) -> dict[str, Any]:
    if ledger is None:
        with _lock:
            ledger = paper.load_ledger()
    return coach.normalize_coach_config(ledger.get("coach_config"))


def save_coach_config(updates: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        ledger = paper.load_ledger()
        merged = dict(coach.normalize_coach_config(ledger.get("coach_config")))
        merged.update(updates or {})
        normalized = coach.normalize_coach_config(merged)
        ledger["coach_config"] = normalized
        paper.save_ledger(ledger)
    return normalized


def build_state_payload() -> dict[str, Any]:
    with _lock:
        ledger = paper.load_ledger()
        watchlist = list(ensure_watchlist(ledger))
        holdings_raw = dict(ledger.get("holdings", {}))
        pending_orders = list(ledger.get("pending_orders", []))
        trades = list(ledger.get("trades", []))
        starting_cash = float(ledger.get("starting_cash", paper.DEFAULT_CASH))
        cash = float(ledger.get("cash", starting_cash))
        realized_pnl = float(ledger.get("realized_pnl", 0.0))
        total_charges = float(ledger.get("total_charges", 0.0))

    pending_syms = [paper.normalize_symbol(str(o.get("symbol", ""))) for o in pending_orders if o.get("symbol")]
    all_symbols = list(dict.fromkeys([*watchlist, *holdings_raw.keys(), *pending_syms]))
    quotes: dict[str, dict[str, Any]] = {}
    if all_symbols:
        try:
            quotes = get_quotes_cached(all_symbols)
        except paper.KiteCLIError:
            # Keep returning ledger state so the UI can show the stale-session banner
            # instead of failing the entire dashboard.
            quotes = {}

    just_filled = process_pending_orders(quotes) if quotes and pending_orders else []
    if just_filled:
        with _lock:
            ledger = paper.load_ledger()
            holdings_raw = dict(ledger.get("holdings", {}))
            pending_orders = list(ledger.get("pending_orders", []))
            trades = list(ledger.get("trades", []))
            cash = float(ledger.get("cash", starting_cash))
            realized_pnl = float(ledger.get("realized_pnl", 0.0))
            total_charges = float(ledger.get("total_charges", 0.0))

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

    # Enrich pending orders with live LTP
    pending_enriched: list[dict[str, Any]] = []
    for o in pending_orders:
        sym = paper.normalize_symbol(str(o.get("symbol", "")))
        q = quotes.get(sym, {})
        ltp = float(q.get("last_price", 0.0) or 0.0)
        pending_enriched.append({**o, "ltp": round(ltp, 2)})

    # Persist daily equity snapshot whenever we have quotes (or no holdings)
    snapshots: list[dict[str, Any]] = []
    with _lock:
        ledger = paper.load_ledger()
        if quotes or not holdings_raw:
            if _record_daily_snapshot(ledger, cash, market_value, invested):
                paper.save_ledger(ledger)
        snapshots = list(ledger.get("snapshots", []))

    total_equity = cash + market_value
    overall_pnl = total_equity - starting_cash
    overall_pnl_pct = (overall_pnl / starting_cash * 100.0) if starting_cash else 0.0
    tags = sorted({str(t.get("tag", "")) for t in trades if t.get("tag")})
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
        "kite_status": get_kite_status(),
        "market_status": get_market_status(),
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
        "pending_orders": pending_enriched,
        "just_filled": just_filled,
        "trades": list(reversed(trades)),
        "tags": tags,
        "snapshots": snapshots,
        "symbol_breakdown": build_symbol_breakdown(trades, holdings_list),
        "coach_config": get_coach_config(ledger),
    }


def resolve_historical_price(symbol: str, trade_date: str) -> dict[str, Any]:
    """Look up the daily closing price for a symbol on (or just before) trade_date (YYYY-MM-DD)."""
    norm = paper.normalize_symbol(symbol)
    ts_iso, is_backdated = paper.parse_trade_date(trade_date)
    target_day = ts_iso[:10]
    candles = get_candles_cached(norm, "day")
    if not candles:
        raise ValueError(f"No historical candles available for {norm}.")

    # Prefer exact day match, otherwise nearest prior trading day (handles weekends/holidays)
    exact = next((c for c in candles if str(c.get("time", ""))[:10] == target_day), None)
    if exact:
        matched = exact
        exact_match = True
    else:
        prior = [c for c in candles if str(c.get("time", ""))[:10] <= target_day]
        if not prior:
            earliest = str(candles[0].get("time", ""))[:10]
            raise ValueError(
                f"No historical price for {norm} on or before {target_day} "
                f"(earliest cached candle: {earliest}). Enter a custom price manually."
            )
        matched = prior[-1]
        exact_match = False

    return {
        "symbol": norm,
        "requested_date": target_day,
        "candle_date": str(matched["time"])[:10],
        "exact_match": exact_match,
        "is_backdated": is_backdated,
        "close": round(float(matched["close"]), 2),
        "open": round(float(matched["open"]), 2),
        "high": round(float(matched["high"]), 2),
        "low": round(float(matched["low"]), 2),
    }


def execute_paper_order(payload: dict[str, Any]) -> dict[str, Any]:
    sym = paper.normalize_symbol(str(payload.get("symbol", "")))
    side = paper.validate_side(payload.get("side"))
    order_type = str(payload.get("order_type", "") or "").upper()
    note = str(payload.get("note", "") or "").strip()
    tag = _normalize_tag(payload.get("tag", ""))
    raw_trade_date = payload.get("trade_date")
    if raw_trade_date is None or str(raw_trade_date).strip() == "":
        raw_trade_date = payload.get("date")
    timestamp, is_backdated = paper.parse_trade_date(
        str(raw_trade_date).strip() if raw_trade_date is not None and str(raw_trade_date).strip() != "" else None
    )
    qty = paper.validate_qty(payload.get("qty"))

    raw_price = payload.get("price")

    # Queue pending LIMIT or SL order if requested
    if order_type in {"LIMIT", "SL"}:
        if is_backdated:
            raise ValueError(f"Backdated trade dates cannot be used with pending {order_type} orders.")
        if raw_price is None or str(raw_price).strip() == "":
            raise ValueError(f"Target price is required for {order_type} orders.")
        target = paper.validate_price(raw_price, "Target price")
        with _lock:
            ledger = paper.load_ledger()
            if side == "SELL":
                owned = int(ledger.get("holdings", {}).get(sym, {}).get("qty", 0))
                if owned < qty:
                    raise ValueError(f"Insufficient holdings for {sym}. Own {owned}, tried to queue SELL {qty}.")
            pending = ledger.setdefault("pending_orders", [])
            next_id = max((int(o.get("id", 0)) for o in pending), default=0) + 1
            order = {
                "id": next_id,
                "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "symbol": sym,
                "side": side,
                "order_type": order_type,
                "qty": qty,
                "price": round(target, 2),
                "note": note,
                "tag": tag,
                "status": "OPEN",
            }
            pending.append(order)
            paper.save_ledger(ledger)
        return {"pending_order": order, "status": "PENDING"}

    if raw_price is not None and str(raw_price).strip() != "":
        price = paper.validate_price(raw_price, "Price")
        default_src = "backdated_manual" if is_backdated else "limit_sim"
        price_source = str(payload.get("_price_source") or default_src)
    elif is_backdated:
        hist = resolve_historical_price(sym, timestamp[:10])
        price = float(hist["close"])
        price_source = "historical_close"
    else:
        quotes = get_quotes_cached([sym])
        q = quotes.get(sym)
        if not q or not q.get("last_price"):
            raise ValueError(f"Could not fetch price for {sym}.")
        price = float(q["last_price"])
        price_source = f"{PROVIDER.name}_ltp"

    charges_detail = PROVIDER.fetch_charges(sym, side, qty, price)
    charges = round(float(charges_detail.get("total", 0.0)), 2)
    stt = round(float(charges_detail.get("transaction_tax", 0.0) or 0.0), 2)
    gross = round(price * qty, 2)

    with _lock:
        ledger = paper.load_ledger()
        trade_stub: dict[str, Any] = {
            "id": len(ledger.get("trades", [])) + 1,
            "timestamp": timestamp,
            "side": side,
            "product": "CNC",
            "symbol": sym,
            "qty": qty,
            "price": round(price, 2),
            "price_source": price_source,
            "gross": gross,
            "charges": charges,
            "stt": stt,
            "net": -round(gross + charges, 2) if side == "BUY" else round(gross - charges, 2),
            "realized_pnl": 0.0,
            "tag": tag,
            "note": note,
            "_is_new_trade": True,
        }
        if is_backdated:
            trade_stub["backdated"] = True

        candidate = dict(ledger)
        candidate["trades"] = [*ledger.get("trades", []), trade_stub]
        updated = paper.recompute_ledger(candidate)

        created_trade = None
        for t in updated["trades"]:
            if t.pop("_is_new_trade", False):
                created_trade = dict(t)
        paper.save_ledger(updated)
    if is_backdated:
        _benchmark_cache.clear()
    return {"trade": created_trade or trade_stub, "charges_detail": charges_detail}


def _read_coach_env() -> dict[str, str]:
    out: dict[str, str] = {}
    if not COACH_ENV_FILE.exists():
        return out
    for raw_line in COACH_ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _write_coach_env(updates: dict[str, str], *, remove_keys: tuple[str, ...] = ()) -> None:
    env = _read_coach_env()
    for rk in remove_keys:
        env.pop(rk, None)
    for k, v in updates.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = str(v).strip()
    COACH_ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}={v}" for k, v in env.items()]
    tmp = COACH_ENV_FILE.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, COACH_ENV_FILE)


def _get_coach_api_key(provider: str, env: dict[str, str] | None = None) -> str:
    data = env if env is not None else _read_coach_env()
    key = data.get("COACH_API_KEY", "").strip()
    if key:
        return key
    if provider == "openrouter":
        return data.get("OPENROUTER_API_KEY", "").strip() or os.environ.get("OPENROUTER_API_KEY", "").strip()
    if provider == "openai":
        return data.get("OPENAI_API_KEY", "").strip() or os.environ.get("OPENAI_API_KEY", "").strip()
    if provider == "anthropic":
        return data.get("ANTHROPIC_API_KEY", "").strip() or os.environ.get("ANTHROPIC_API_KEY", "").strip()
    return ""


def _build_coach_context_payload(symbol: str = "NSE:NIFTYBEES", interval: str = "day") -> tuple[dict[str, Any], dict[str, Any]]:
    st = build_state_payload()
    sym = paper.normalize_symbol(symbol) if symbol else "NSE:NIFTYBEES"
    iv = interval if interval in INTERVAL_DAYS else "day"
    candles: list[dict[str, Any]] = []
    quotes: dict[str, dict[str, Any]] = {}
    try:
        candles = get_candles_cached(sym, iv)
    except Exception:
        candles = []
    try:
        quotes = get_quotes_cached([sym])
    except Exception:
        quotes = {}
    active_quote = quotes.get(sym)
    chart_ex = coach.explain_chart(
        symbol=sym,
        interval=iv,
        candles=candles,
        quote=active_quote,
        config=st["coach_config"],
    )
    ctx = coach.build_chat_context(
        summary=st["summary"],
        holdings=st["holdings"],
        trades=st["trades"],
        pending_orders=st["pending_orders"],
        market_status=st["market_status"],
        active_symbol=sym,
        active_interval=iv,
        active_quote=active_quote,
        chart_explain=chart_ex,
        config=st["coach_config"],
    )
    return ctx, st["coach_config"]


def _read_mcp_env() -> dict[str, str]:
    out: dict[str, str] = {}
    if not MCP_ENV_FILE.exists():
        return out
    for raw_line in MCP_ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _write_mcp_env(updates: dict[str, str]) -> None:
    env = _read_mcp_env()
    env.update(updates)
    MCP_ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}={v}" for k, v in env.items()]
    tmp = MCP_ENV_FILE.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, MCP_ENV_FILE)


def _redact_secrets(text: str, env: dict[str, str]) -> str:
    res = text
    for key in ("PAPER_KITE_MCP_TOKEN", "PAPER_KITE_MCP_SECRET_PATH"):
        val = env.get(key, "")
        if val and len(val) >= 6:
            res = res.replace(val, "[REDACTED]")
    return res


def _tail_file(path: Path, lines: int = 30, env: dict[str, str] | None = None) -> list[str]:
    if not path.exists():
        return []
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
        if env:
            return [_redact_secrets(line, env) for line in raw_lines]
        return raw_lines
    except Exception:
        return []


def _probe_url(url: str, timeout: float = 2.0) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        r = requests.get(url, timeout=timeout)
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        payload = None
        try:
            payload = r.json()
        except Exception:
            pass
        return {
            "url": url,
            "ok": r.status_code == 200 and bool(payload and payload.get("ok")),
            "status_code": r.status_code,
            "latency_ms": latency_ms,
            "error": None,
        }
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "url": url,
            "ok": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "error": str(exc),
        }


def _launchd_info(label: str) -> dict[str, Any]:
    try:
        proc = subprocess.run(["launchctl", "list", label], capture_output=True, text=True, check=False, timeout=2.0)
        if proc.returncode != 0:
            return {"label": label, "loaded": False, "pid": None, "last_exit": None}
        pid = None
        last_exit = None
        for line in proc.stdout.splitlines():
            if '"PID"' in line:
                parts = line.split("=", 1)
                if len(parts) == 2:
                    raw = parts[1].strip().rstrip(";")
                    if raw.isdigit():
                        pid = int(raw)
            elif '"LastExitStatus"' in line:
                parts = line.split("=", 1)
                if len(parts) == 2:
                    raw = parts[1].strip().rstrip(";")
                    if raw.lstrip("-").isdigit():
                        last_exit = int(raw)
        return {"label": label, "loaded": True, "pid": pid, "last_exit": last_exit}
    except Exception:
        return {"label": label, "loaded": False, "pid": None, "last_exit": None}


def _check_mcp_clients() -> list[dict[str, Any]]:
    candidates = [
        ("Antigravity", Path.home() / ".gemini" / "config" / "mcp_config.json"),
        ("Claude Desktop", Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"),
    ]
    out: list[dict[str, Any]] = []
    for name, cfg_path in candidates:
        registered = False
        transport = None
        if cfg_path.exists():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                entry = (data.get("mcpServers") or {}).get("paper-kite")
                if isinstance(entry, dict):
                    registered = True
                    transport = "http" if "url" in entry else "stdio"
            except Exception:
                pass
        out.append({"name": name, "path": str(cfg_path), "registered": registered, "transport": transport})
    return out


def build_settings_status() -> dict[str, Any]:
    with _lock:
        ledger = paper.load_ledger()
    ledger_size = paper.LEDGER_PATH.stat().st_size if paper.LEDGER_PATH.exists() else 0

    mcp_env = _read_mcp_env()
    public_host = mcp_env.get("PAPER_KITE_PUBLIC_MCP_HOST", "").strip()
    rate_limit = int(mcp_env.get("PAPER_KITE_MCP_RATE_LIMIT", "60") or "60")
    local_probe = _probe_url(f"{MCP_LOCAL_URL}/healthz", timeout=1.5)
    mcp_launchd = _launchd_info(MCP_LAUNCHD_LABEL)
    web_launchd = _launchd_info(WEB_LAUNCHD_LABEL)

    kite_path = shutil.which("kite") or str(Path.home() / ".local" / "bin" / "kite")
    kite_ok = Path(kite_path).exists()

    oidc_cfg = OIDC_SERVICE.config
    return {
        "general": {
            "mode": "PAPER_TRADING",
            "host": HOST,
            "port": PORT,
            "ledger_path": str(paper.LEDGER_PATH),
            "ledger_size_bytes": ledger_size,
            "starting_cash": round(float(ledger.get("starting_cash", paper.DEFAULT_CASH)), 2),
            "holding_count": len(ledger.get("holdings", {}) or {}),
            "trade_count": len(ledger.get("trades", []) or []),
            "watchlist_count": len(ledger.get("watchlist", []) or []),
            "snapshot_count": len((ledger.get("snapshots") or ledger.get("equity_snapshots") or [])),
            "kite_cli_path": kite_path,
            "kite_cli_available": kite_ok,
        },
        "mcp": {
            "configured": MCP_ENV_FILE.exists(),
            "env_file_path": str(MCP_ENV_FILE),
            "local_url": MCP_LOCAL_URL,
            "public_host": public_host,
            "bearer_endpoint": f"https://{public_host}/mcp" if public_host else f"{MCP_LOCAL_URL}/mcp",
            "secret_path_endpoint": f"https://{public_host}/mcp/<secret-from-mcp.env>" if public_host else "",
            "token_configured": bool(mcp_env.get("PAPER_KITE_MCP_TOKEN")),
            "secret_path_configured": bool(mcp_env.get("PAPER_KITE_MCP_SECRET_PATH")),
            "rate_limit_per_min": rate_limit,
            "live_health": local_probe,
            "launchd": mcp_launchd,
            "capabilities": {"tools": 11, "resources": 3, "prompts": 2},
            "clients": _check_mcp_clients(),
            "stdio_snippet": {
                "mcpServers": {
                    "paper-kite": {
                        "command": str(ROOT / ".venv" / "bin" / "python"),
                        "args": [str(ROOT / "mcp_server.py")],
                        "env": {
                            "PATH": "/Users/gauravsingh/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                        },
                    }
                }
            },
            "logs": {
                "out": _tail_file(MCP_LOG_OUT, lines=30, env=mcp_env),
                "err": _tail_file(MCP_LOG_ERR, lines=30, env=mcp_env),
            },
        },
        "coach": {
            **get_coach_config(ledger),
            "api_key_configured": bool(_get_coach_api_key(get_coach_config(ledger)["llm_provider"])),
            "base_url": _read_coach_env().get("COACH_BASE_URL", ""),
            "env_file_path": str(COACH_ENV_FILE),
        },
        "auth": {
            "oidc_enabled": oidc_cfg.enabled,
            "oidc_only": oidc_cfg.oidc_only,
            "provider_name": oidc_cfg.provider_name,
            "issuer": oidc_cfg.issuer,
            "client_id": oidc_cfg.client_id,
            "allowed_group": oidc_cfg.allowed_group,
            "allowed_emails_count": len(oidc_cfg.allowed_emails),
            "session_ttl_seconds": oidc_cfg.session_ttl_seconds,
            "env_file_exists": oidc.DEFAULT_ENV_FILE.exists(),
        },
        "kite_connect": kite_connect.get_status(verify=False),
        "system": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "server_uptime_sec": int(time.time() - SERVER_STARTED_AT),
            "web_launchd": web_launchd,
            "mcp_launchd": mcp_launchd,
            "web_logs": {
                "out": _tail_file(WEB_LOG_OUT, lines=20),
                "err": _tail_file(WEB_LOG_ERR, lines=20),
            },
        },
    }


def _handle_mcp_settings_action(body: dict[str, Any]) -> dict[str, Any]:
    action = str(body.get("action", "")).strip().lower()
    if action == "restart":
        uid = os.getuid()
        proc = subprocess.run(
            ["launchctl", "kickstart", "-k", f"gui/{uid}/{MCP_LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10.0,
        )
        if proc.returncode != 0:
            raise ValueError((proc.stderr or proc.stdout).strip() or "Failed to restart MCP LaunchAgent.")
        time.sleep(0.8)
        return {"ok": True, "action": "restart", "health": _probe_url(f"{MCP_LOCAL_URL}/healthz", timeout=2.0)}

    if action == "probe":
        mcp_env = _read_mcp_env()
        public_host = mcp_env.get("PAPER_KITE_PUBLIC_MCP_HOST", "").strip()
        local_probe = _probe_url(f"{MCP_LOCAL_URL}/healthz", timeout=2.0)
        public_probe = _probe_url(f"https://{public_host}/healthz", timeout=4.0) if public_host else None
        return {"ok": True, "action": "probe", "local": local_probe, "public": public_probe}

    if action == "update_config":
        updates: dict[str, str] = {}
        if "rate_limit_per_min" in body:
            rl = int(body["rate_limit_per_min"])
            if rl < 1 or rl > 1000:
                raise ValueError("rate_limit_per_min must be between 1 and 1000.")
            updates["PAPER_KITE_MCP_RATE_LIMIT"] = str(rl)
        if "public_host" in body:
            ph = str(body["public_host"] or "").strip().lower()
            if "/" in ph or " " in ph:
                raise ValueError("public_host must be a bare hostname (no protocol or slashes).")
            updates["PAPER_KITE_PUBLIC_MCP_HOST"] = ph
        if not updates:
            raise ValueError("No valid settings provided.")
        _write_mcp_env(updates)
        # Restart MCP service so updated settings take effect immediately
        uid = os.getuid()
        subprocess.run(
            ["launchctl", "kickstart", "-k", f"gui/{uid}/{MCP_LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10.0,
        )
        time.sleep(0.8)
        return {
            "ok": True,
            "action": "update_config",
            "updated": list(updates.keys()),
            "health": _probe_url(f"{MCP_LOCAL_URL}/healthz", timeout=2.0),
        }

    raise ValueError("action must be 'restart', 'probe', or 'update_config'.")


def _require_finite_number(val: Any, label: str, *, min_val: float | None = None) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"Invalid backup: {label} must be a finite number.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid backup: {label} must be a finite number.") from exc
    if not math.isfinite(num):
        raise ValueError(f"Invalid backup: {label} must be finite (no NaN/Infinity).")
    if min_val is not None and num < min_val:
        raise ValueError(f"Invalid backup: {label} must be >= {min_val}.")
    return num


def _require_pos_int(val: Any, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ValueError(f"Invalid backup: {label} must be a positive integer.")
    return val


def _validate_backup_ledger(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError("Backup file must be a JSON object.")
    required = ("starting_cash", "cash", "holdings", "trades")
    for key in required:
        if key not in obj:
            raise ValueError(f"Invalid backup: missing required field '{key}'.")
    starting_cash = _require_finite_number(obj["starting_cash"], "starting_cash")
    cash = _require_finite_number(obj["cash"], "cash", min_val=0.0)
    if starting_cash <= 0:
        raise ValueError("Invalid backup: starting_cash must be > 0.")
    if not isinstance(obj["holdings"], dict) or not isinstance(obj["trades"], list):
        raise ValueError("Invalid backup: holdings must be an object and trades must be a list.")

    clean_holdings: dict[str, dict[str, Any]] = {}
    for raw_sym, pos in obj["holdings"].items():
        sym = paper.normalize_symbol(str(raw_sym))
        if not isinstance(pos, dict):
            raise ValueError(f"Invalid backup: holding '{sym}' must be an object.")
        qty = _require_pos_int(pos.get("qty"), f"holdings[{sym}].qty")
        avg_price = _require_finite_number(pos.get("avg_price"), f"holdings[{sym}].avg_price", min_val=0.0)
        clean_pos = dict(pos)
        clean_pos["qty"] = qty
        clean_pos["avg_price"] = round(avg_price, 4)
        clean_holdings[sym] = clean_pos

    clean_trades: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for idx, t in enumerate(obj["trades"]):
        if not isinstance(t, dict):
            raise ValueError(f"Invalid backup: trades[{idx}] must be an object.")
        sym = paper.normalize_symbol(str(t.get("symbol", "")))
        side = str(t.get("side", "")).upper()
        if side not in ("BUY", "SELL"):
            raise ValueError(f"Invalid backup: trades[{idx}].side must be BUY or SELL.")
        qty = _require_pos_int(t.get("qty"), f"trades[{idx}].qty")
        price = _require_finite_number(t.get("price"), f"trades[{idx}].price", min_val=0.0)
        gross = _require_finite_number(t.get("gross", price * qty), f"trades[{idx}].gross", min_val=0.0)
        charges = _require_finite_number(t.get("charges", 0.0), f"trades[{idx}].charges", min_val=0.0)
        net = _require_finite_number(t.get("net", 0.0), f"trades[{idx}].net")
        realized = _require_finite_number(t.get("realized_pnl", 0.0), f"trades[{idx}].realized_pnl")
        tid = t.get("id")
        if tid is not None:
            tid = _require_pos_int(tid, f"trades[{idx}].id")
            if tid in seen_ids:
                raise ValueError(f"Invalid backup: duplicate trade id {tid}.")
            seen_ids.add(tid)
        ts = t.get("timestamp")
        if ts is not None and not isinstance(ts, str):
            raise ValueError(f"Invalid backup: trades[{idx}].timestamp must be a string.")
        ct = dict(t)
        ct["symbol"] = sym
        ct["side"] = side
        ct["qty"] = qty
        ct["price"] = round(price, 2)
        ct["gross"] = round(gross, 2)
        ct["charges"] = round(charges, 2)
        ct["net"] = round(net, 2)
        ct["realized_pnl"] = round(realized, 2)
        clean_trades.append(ct)

    if "pending_orders" in obj:
        if not isinstance(obj["pending_orders"], list):
            raise ValueError("Invalid backup: pending_orders must be a list.")
        for idx, o in enumerate(obj["pending_orders"]):
            if not isinstance(o, dict):
                raise ValueError(f"Invalid backup: pending_orders[{idx}] must be an object.")
            paper.normalize_symbol(str(o.get("symbol", "")))
            side = str(o.get("side", "")).upper()
            if side not in ("BUY", "SELL"):
                raise ValueError(f"Invalid backup: pending_orders[{idx}].side must be BUY or SELL.")
            _require_pos_int(o.get("qty"), f"pending_orders[{idx}].qty")
            _require_finite_number(o.get("price"), f"pending_orders[{idx}].price", min_val=0.0)

    if "watchlist" in obj:
        if not isinstance(obj["watchlist"], list):
            raise ValueError("Invalid backup: watchlist must be a list.")
        clean_wl = [paper.normalize_symbol(str(s)) for s in obj["watchlist"]]
    else:
        clean_wl = None

    if "profile" in obj and obj["profile"] is not None and not isinstance(obj["profile"], dict):
        raise ValueError("Invalid backup: profile must be an object.")

    for snap_key in ("snapshots", "equity_snapshots"):
        if snap_key in obj:
            snaps = obj[snap_key]
            if not isinstance(snaps, list):
                raise ValueError(f"Invalid backup: {snap_key} must be a list.")
            for idx, s in enumerate(snaps):
                if not isinstance(s, dict):
                    raise ValueError(f"Invalid backup: {snap_key}[{idx}] must be an object.")
                for k, v in s.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isfinite(float(v)):
                        raise ValueError(f"Invalid backup: {snap_key}[{idx}].{k} must be finite.")

    restored = dict(obj)
    restored["starting_cash"] = round(starting_cash, 2)
    restored["cash"] = round(cash, 2)
    restored["realized_pnl"] = round(_require_finite_number(obj.get("realized_pnl", 0.0), "realized_pnl"), 2)
    restored["total_charges"] = round(_require_finite_number(obj.get("total_charges", 0.0), "total_charges", min_val=0.0), 2)
    restored["holdings"] = clean_holdings
    restored["trades"] = clean_trades
    if clean_wl is not None:
        restored["watchlist"] = clean_wl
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

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "SAMEORIGIN")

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
        self._send_security_headers()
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
        self._send_security_headers()
        for c in cookies or ():
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, *, code: int = 302, cookies: list[str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self._send_security_headers()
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

                if path == "/auth/logout":
                    self._handle_logout()
                    return

                # Public static assets (CSS, PWA manifest, icons); everything else requires a session.
                if path not in PUBLIC_STATIC_PATHS and not self._current_session():
                    if path.startswith("/api/"):
                        self._send_json(401, {"error": "Authentication required"})
                    else:
                        next_target = self.path if self.path.startswith("/") else "/"
                        self._redirect(f"/login?next={quote(oidc.sanitize_next_url(next_target), safe='')}", code=302)
                    return

            if path == "/callback":
                status_param = (qs.get("status", [""])[0] or "").strip().lower()
                request_token = (qs.get("request_token", [""])[0] or "").strip()
                if status_param == "error" or not request_token:
                    err_text = (qs.get("message", [""])[0] or "Missing request_token from Zerodha redirect.").strip()
                    page = (
                        "<!doctype html><html><head><meta charset='utf-8'><title>Kite Connect Login Failed</title>"
                        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:48px;text-align:center}"
                        ".card{max-width:460px;margin:0 auto;background:#1e293b;border:1px solid #334155;border-radius:12px;padding:28px}"
                        "a{color:#38bdf8;text-decoration:none}</style></head><body><div class='card'>"
                        "<h2>Kite Connect Login Failed</h2>"
                        f"<p>{html.escape(err_text)}</p>"
                        "<p><a href='/'>← Back to paper-kite</a></p></div></body></html>"
                    )
                    self._send_html(400, page.encode("utf-8"))
                    return
                try:
                    ex = kite_connect.exchange_request_token(request_token)
                    verified = kite_connect.verify_session()
                except Exception as exc:
                    page = (
                        "<!doctype html><html><head><meta charset='utf-8'><title>Kite Connect Error</title>"
                        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:48px;text-align:center}"
                        ".card{max-width:460px;margin:0 auto;background:#1e293b;border:1px solid #334155;border-radius:12px;padding:28px}"
                        "a{color:#38bdf8;text-decoration:none}</style></head><body><div class='card'>"
                        "<h2>Kite Connect Token Exchange Failed</h2>"
                        f"<p>{html.escape(str(exc))}</p>"
                        "<p><a href='/'>← Back to paper-kite</a></p></div></body></html>"
                    )
                    self._send_html(502, page.encode("utf-8"))
                    return
                user_label = html.escape(
                    f"{verified.get('user_name') or ex.get('user_name') or ''} ({verified.get('user_id') or ex.get('user_id') or ''})".strip()
                )
                margin_line = (
                    f"<p>Equity net margin: <strong>₹{float(verified.get('equity_net_margin') or 0):,.2f}</strong></p>"
                    if verified.get("ok")
                    else f"<p>Session saved, verification warning: {html.escape(str(verified.get('error') or ''))}</p>"
                )
                page = (
                    "<!doctype html><html><head><meta charset='utf-8'><title>Kite Connect Connected</title>"
                    "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:48px;text-align:center}"
                    ".card{max-width:460px;margin:0 auto;background:#1e293b;border:1px solid #334155;border-radius:12px;padding:28px}"
                    ".ok{color:#4ade80}a{color:#38bdf8;text-decoration:none}</style></head><body><div class='card'>"
                    "<h2 class='ok'>✓ Kite Connect Session Active</h2>"
                    f"<p>{user_label}</p>{margin_line}"
                    "<p><a href='/'>← Back to paper-kite</a></p></div></body></html>"
                )
                self._send_html(200, page.encode("utf-8"))
                return
            if path == "/api/kite-connect/status":
                verify_flag = (qs.get("verify", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
                self._send_json(200, kite_connect.get_status(verify=verify_flag))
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
            if path == "/api/search":
                q = qs.get("q", [""])[0]
                limit_raw = qs.get("limit", ["12"])[0]
                try:
                    limit = int(limit_raw)
                except ValueError:
                    limit = 12
                self._send_json(200, {"query": q, "results": search_instruments(q, limit)})
                return
            if path == "/api/benchmark":
                sym = qs.get("symbol", [BENCHMARK_SYMBOL])[0]
                self._send_json(200, build_benchmark_payload(sym))
                return
            if path in ("/api/export/holdings.csv", "/api/export/trades.csv"):
                csv_text = _build_holdings_csv() if path.endswith("holdings.csv") else _build_trades_csv()
                fname = "paper-kite-holdings.csv" if path.endswith("holdings.csv") else "paper-kite-trades.csv"
                body = csv_text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/settings/status":
                self._send_json(200, build_settings_status())
                return
            if path == "/api/settings/coach/usage":
                env = _read_coach_env()
                api_key = _get_coach_api_key("openrouter", env)
                if not api_key:
                    self._send_json(
                        200,
                        {
                            "ok": False,
                            "configured": False,
                            "provider": "openrouter",
                            "error": "No OpenRouter API key configured.",
                        },
                    )
                    return
                try:
                    usage = coach.fetch_openrouter_key_usage(api_key)
                except Exception as exc:
                    self._send_json(
                        200,
                        {
                            "ok": False,
                            "configured": True,
                            "provider": "openrouter",
                            "error": str(exc),
                        },
                    )
                    return
                self._send_json(
                    200,
                    {"ok": True, "configured": True, "provider": "openrouter", **usage},
                )
                return
            if path == "/api/coach/config":
                self._send_json(200, {"config": get_coach_config()})
                return
            if path == "/api/coach/explain":
                sym = paper.normalize_symbol(qs.get("symbol", ["NSE:NIFTYBEES"])[0])
                interval = qs.get("interval", ["day"])[0]
                candles = get_candles_cached(sym, interval)
                quotes = get_quotes_cached([sym])
                cfg = get_coach_config()
                self._send_json(
                    200,
                    coach.explain_chart(
                        symbol=sym,
                        interval=interval,
                        candles=candles,
                        quote=quotes.get(sym),
                        config=cfg,
                    ),
                )
                return
            if path == "/api/coach/debrief":
                st = build_state_payload()
                self._send_json(
                    200,
                    coach.build_portfolio_debrief(
                        summary=st["summary"],
                        holdings=st["holdings"],
                        trades=st["trades"],
                        symbol_breakdown=st["symbol_breakdown"],
                        config=st["coach_config"],
                    ),
                )
                return
            if path == "/api/coach/context":
                sym = qs.get("symbol", ["NSE:NIFTYBEES"])[0]
                iv = qs.get("interval", ["day"])[0]
                ctx, cfg = _build_coach_context_payload(sym, iv)
                self._send_json(200, {"context": ctx, "provider": cfg["llm_provider"], "model": cfg["llm_model"]})
                return
            if path == "/api/quotes":
                raw_syms = qs.get("symbols", [""])[0]
                syms = [s for s in raw_syms.split(",") if s.strip()]
                self._send_json(200, get_quotes_cached(syms))
                return
            if path == "/api/historical-price":
                sym = qs.get("symbol", [""])[0]
                trade_date = qs.get("date", [""])[0]
                if not sym or not trade_date:
                    raise ValueError("Both 'symbol' and 'date' query parameters are required.")
                self._send_json(200, resolve_historical_price(sym, trade_date))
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
        except paper.KiteAuthError as exc:
            _set_kite_status(False, auth_expired=True, message=str(exc))
            self._send_json(
                401,
                {"error": str(exc), "auth_expired": True, "reauth_cmd": "kite auth login"},
            )
            return
        except paper.KiteCLIError as exc:
            _set_kite_status(False, auth_expired=False, message=str(exc))
            self._send_json(502, {"error": str(exc), "auth_expired": False})
            return
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})
            return

        # Static files
        if path == "/":
            file_path = WEB_DIR / "index.html"
        elif path == "/apple-touch-icon.png":
            file_path = WEB_DIR / "icons" / "apple-touch-icon.png"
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
            if path == "/api/pending/cancel":
                oid = int(body.get("id", 0))
                with _lock:
                    ledger = paper.load_ledger()
                    before = list(ledger.get("pending_orders", []))
                    after = [o for o in before if int(o.get("id", 0)) != oid]
                    if len(after) == len(before):
                        raise ValueError(f"Pending order #{oid} not found.")
                    ledger["pending_orders"] = after
                    paper.save_ledger(ledger)
                self._send_json(200, {"ok": True, "cancelled_id": oid})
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
            if path == "/api/settings/mcp":
                result = _handle_mcp_settings_action(body)
                self._send_json(200, result)
                return
            if path == "/api/coach/config":
                saved = save_coach_config(body)
                self._send_json(200, {"ok": True, "config": saved})
                return
            if path == "/api/settings/coach/key":
                updates: dict[str, str] = {}
                remove_keys: list[str] = []
                if body.get("clear_api_key"):
                    remove_keys.extend(["COACH_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"])
                elif "api_key" in body:
                    raw_key = str(body.get("api_key") or "").strip()
                    if raw_key:
                        if "\n" in raw_key or "\r" in raw_key:
                            raise ValueError("Invalid API key format.")
                        updates["COACH_API_KEY"] = raw_key
                if "base_url" in body:
                    raw_url = str(body.get("base_url") or "").strip()
                    if raw_url and not (raw_url.startswith("http://") or raw_url.startswith("https://")):
                        raise ValueError("Base URL must start with http:// or https://")
                    if raw_url:
                        updates["COACH_BASE_URL"] = raw_url
                    else:
                        remove_keys.append("COACH_BASE_URL")
                _write_coach_env(updates, remove_keys=tuple(remove_keys))
                cfg = get_coach_config()
                env = _read_coach_env()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "api_key_configured": bool(_get_coach_api_key(cfg["llm_provider"], env)),
                        "base_url": env.get("COACH_BASE_URL", ""),
                    },
                )
                return
            if path == "/api/settings/coach/probe":
                cfg = get_coach_config()
                env = _read_coach_env()
                api_key = _get_coach_api_key(cfg["llm_provider"], env)
                base_url = env.get("COACH_BASE_URL", "")
                res = coach.call_llm_chat(
                    messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                    config=cfg,
                    context=None,
                    api_key=api_key,
                    base_url=base_url,
                    timeout=20.0,
                )
                self._send_json(
                    200,
                    {"ok": True, "provider": res["provider"], "model": res["model"], "reply": res["reply"]},
                )
                return
            if path == "/api/settings/coach/discover":
                env = _read_coach_env()
                custom_url = str(body.get("base_url") or env.get("COACH_BASE_URL", "") or "").strip()
                servers = coach.discover_local_models(custom_url)
                self._send_json(200, {"ok": True, "servers": servers})
                return
            if path == "/api/coach/chat":
                messages = body.get("messages") or []
                if not isinstance(messages, list):
                    raise ValueError("messages must be a list.")
                include_ctx = bool(body.get("include_context", True))
                sym = str(body.get("symbol") or "NSE:NIFTYBEES")
                iv = str(body.get("interval") or "day")
                ctx = None
                if include_ctx:
                    ctx, cfg = _build_coach_context_payload(sym, iv)
                else:
                    cfg = get_coach_config()
                env = _read_coach_env()
                api_key = _get_coach_api_key(cfg["llm_provider"], env)
                base_url = env.get("COACH_BASE_URL", "")
                res = coach.call_llm_chat(
                    messages=messages,
                    config=cfg,
                    context=ctx,
                    api_key=api_key,
                    base_url=base_url,
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "reply": res["reply"],
                        "provider": res["provider"],
                        "model": res["model"],
                        "usage": res["usage"],
                        "context_snapshot": ctx,
                    },
                )
                return
            if path == "/api/coach/chat/stream":
                messages = body.get("messages") or []
                if not isinstance(messages, list):
                    raise ValueError("messages must be a list.")
                include_ctx = bool(body.get("include_context", True))
                sym = str(body.get("symbol") or "NSE:NIFTYBEES")
                iv = str(body.get("interval") or "day")
                ctx = None
                if include_ctx:
                    ctx, cfg = _build_coach_context_payload(sym, iv)
                else:
                    cfg = get_coach_config()
                env = _read_coach_env()
                api_key = _get_coach_api_key(cfg["llm_provider"], env)
                base_url = env.get("COACH_BASE_URL", "")

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                try:
                    for ev in coach.stream_llm_chat(
                        messages=messages,
                        config=cfg,
                        context=ctx,
                        api_key=api_key,
                        base_url=base_url,
                    ):
                        line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                        self.wfile.write(line)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if path == "/api/coach/check":
                sym = paper.normalize_symbol(str(body.get("symbol", "")))
                side = str(body.get("side", "BUY")).upper()
                order_type = str(body.get("order_type", "MARKET")).upper()
                qty = int(body.get("qty", 1))
                price = float(body.get("price", 0) or 0)
                if qty <= 0 or price <= 0:
                    raise ValueError("qty and price must be positive.")
                charges_detail = paper.fetch_charges(sym, side, qty, price)
                charges_total = float(charges_detail.get("total") or 0.0)
                st = build_state_payload()
                holding = next((h for h in st["holdings"] if h["symbol"] == sym), None)
                candles: list[dict[str, Any]] = []
                try:
                    candles = get_candles_cached(sym, "day")
                except Exception:
                    candles = []
                result = coach.evaluate_pre_trade(
                    symbol=sym,
                    side=side,
                    order_type=order_type,
                    qty=qty,
                    price=price,
                    charges_total=charges_total,
                    summary=st["summary"],
                    holding=holding,
                    candles=candles,
                    market_status=st["market_status"],
                    tag=str(body.get("tag", "") or ""),
                    note=str(body.get("note", "") or ""),
                    config=st["coach_config"],
                )
                self._send_json(200, result)
                return
            if path == "/api/backup/restore":
                restored = _validate_backup_ledger(body)
                backup_name = None
                with _lock:
                    if paper.LEDGER_PATH.exists():
                        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
                        backup_path = paper.LEDGER_PATH.with_name(f"paper_ledger.pre-restore-{stamp}.json")
                        shutil.copy2(paper.LEDGER_PATH, backup_path)
                        backup_name = backup_path.name
                    paper.save_ledger(restored)
                self._send_json(
                    200,
                    {"ok": True, "trades": len(restored.get("trades", [])), "backup": backup_name},
                )
                return
            if path == "/api/kite-connect/login":
                raw_token = str(body.get("request_token") or body.get("url") or "").strip()
                if not raw_token:
                    self._send_json(400, {"error": "Provide request_token or redirect URL."})
                    return
                try:
                    kite_connect.exchange_request_token(raw_token)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:
                    self._send_json(502, {"error": str(exc)})
                    return
                self._send_json(200, kite_connect.get_status(verify=True))
                return
            if path == "/api/kite-connect/logout":
                deleted = kite_connect.clear_session()
                self._send_json(200, {"ok": True, "deleted": deleted, "status": kite_connect.get_status(verify=False)})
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
