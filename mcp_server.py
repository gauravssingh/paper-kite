#!/usr/bin/env python3
"""MCP (Model Context Protocol) server for paper-kite.

Exposes full paper-trading simulator functionality to LLMs (Claude Desktop,
Antigravity, Cursor, Claude Code, etc.) via stdio (default) or streamable-http.

SAFETY: Only calls read-only Zerodha `kite` CLI commands (`market quote`,
`market ltp`, `historical candles`, `margins charges`) and only mutates the
local virtual ledger (`paper_ledger.json`). NEVER places real orders.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import sys
import threading
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

import paper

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

INTERVAL_DAYS: dict[str, int] = {
    "5minute": 5,
    "15minute": 10,
    "60minute": 30,
    "day": 180,
}

_lock = threading.Lock()

mcp = MCPServer(
    name="paper-kite",
    title="paper-kite Virtual Trading Simulator",
    instructions=(
        "paper-kite is a safe virtual (paper) trading simulator for Indian equities & ETFs "
        "(NSE/BSE) backed by read-only Zerodha Kite CLI market data. "
        "It NEVER places real orders — all trades update only the local virtual ledger "
        "(paper_ledger.json). Use get_quotes / get_historical_candles / estimate_charges "
        "before calling place_paper_order. Only call reset_paper_account(confirm=True) "
        "when the user explicitly asks to wipe and reset their virtual portfolio."
    ),
    version="1.0.0",
)


def _safe_call(fn, *args, **kwargs):
    """Run a `paper.*` helper safely: capture stdout noise and convert sys.exit to ValueError."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            return fn(*args, **kwargs)
    except SystemExit as exc:
        msg = str(exc.code) if exc.code is not None else "kite command failed"
        raise ValueError(msg) from exc


def _load_ledger() -> dict[str, Any]:
    return _safe_call(paper.load_ledger)


def _save_ledger(ledger: dict[str, Any]) -> None:
    _safe_call(paper.save_ledger, ledger)


def _ensure_watchlist(ledger: dict[str, Any]) -> list[str]:
    wl = ledger.get("watchlist")
    if not isinstance(wl, list) or not wl:
        ledger["watchlist"] = list(DEFAULT_WATCHLIST)
        _save_ledger(ledger)
    return ledger["watchlist"]


def _format_quote(symbol: str, q: dict[str, Any]) -> dict[str, Any]:
    ohlc = q.get("ohlc", {}) or {}
    ltp = float(q.get("last_price", 0.0) or 0.0)
    prev_close = float(ohlc.get("close", 0.0) or 0.0)
    change = round(ltp - prev_close, 2) if prev_close else 0.0
    change_pct = round((change / prev_close) * 100.0, 2) if prev_close else 0.0
    return {
        "symbol": symbol,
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


def _build_portfolio_state() -> dict[str, Any]:
    with _lock:
        ledger = _load_ledger()
        watchlist = list(_ensure_watchlist(ledger))
        holdings_raw = dict(ledger.get("holdings", {}))
        trades = list(ledger.get("trades", []))
        starting_cash = float(ledger.get("starting_cash", paper.DEFAULT_CASH))
        cash = float(ledger.get("cash", starting_cash))
        realized_pnl = float(ledger.get("realized_pnl", 0.0))
        total_charges = float(ledger.get("total_charges", 0.0))

    all_symbols = list(dict.fromkeys([*watchlist, *holdings_raw.keys()]))
    quotes = _safe_call(paper.fetch_quotes, all_symbols) if all_symbols else {}

    watchlist_items = [_format_quote(sym, quotes.get(sym, {})) for sym in watchlist]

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
    for h in holdings_list:
        h["weight_pct"] = round((h["current_value"] / total_equity * 100.0), 2) if total_equity else 0.0

    overall_pnl = total_equity - starting_cash
    overall_pnl_pct = (overall_pnl / starting_cash * 100.0) if starting_cash else 0.0
    sells = [t for t in trades if t.get("side") == "SELL"]
    wins = sum(1 for t in sells if float(t.get("realized_pnl", 0.0)) > 0)
    win_rate_pct = round((wins / len(sells)) * 100.0, 2) if sells else None
    fee_drag_pct = round((total_charges / invested) * 100.0, 4) if invested else 0.0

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
            "fee_drag_pct": fee_drag_pct,
            "total_equity": round(total_equity, 2),
            "overall_pnl": round(overall_pnl, 2),
            "overall_pnl_pct": round(overall_pnl_pct, 2),
            "open_positions": len(holdings_list),
            "total_trades": len(trades),
            "closed_sells": len(sells),
            "winning_sells": wins,
            "win_rate_pct": win_rate_pct,
        },
        "holdings": holdings_list,
        "watchlist": watchlist_items,
    }


@mcp.tool()
def get_portfolio_state() -> dict[str, Any]:
    """Get the full virtual portfolio state: summary KPIs, live holdings with weights/P&L, and watchlist quotes."""
    return _build_portfolio_state()


@mcp.tool()
def get_quotes(symbols: list[str]) -> dict[str, Any]:
    """Fetch live NSE/BSE market quotes (LTP, OHLC, prev_close, change, volume, circuits) via read-only kite CLI.

    Args:
        symbols: List of symbols such as ["NIFTYBEES", "INFY", "BSE:TCS"]. Exchange defaults to NSE.
    """
    norm = list(dict.fromkeys(paper.normalize_symbol(s) for s in symbols if s.strip()))
    if not norm:
        raise ValueError("Provide at least one symbol.")
    raw = _safe_call(paper.fetch_quotes, norm)
    return {
        "count": len(norm),
        "quotes": [_format_quote(s, raw[s]) for s in norm if isinstance(raw.get(s), dict)],
        "missing": [s for s in norm if not isinstance(raw.get(s), dict)],
    }


@mcp.tool()
def get_ltp(symbols: list[str]) -> dict[str, float]:
    """Fetch fast Last Traded Prices (LTP) for one or more NSE/BSE symbols via read-only kite CLI.

    Args:
        symbols: List of symbols such as ["NIFTYBEES", "HDFCBANK", "BSE:TCS"].
    """
    norm = list(dict.fromkeys(paper.normalize_symbol(s) for s in symbols if s.strip()))
    if not norm:
        raise ValueError("Provide at least one symbol.")
    return _safe_call(paper.fetch_ltps, norm)


@mcp.tool()
def get_historical_candles(
    symbol: str,
    interval: Literal["5minute", "15minute", "60minute", "day"] = "day",
    days: int | None = None,
) -> dict[str, Any]:
    """Fetch historical OHLCV candlestick data via read-only kite CLI.

    Args:
        symbol: Symbol like "NIFTYBEES" or "NSE:INFY".
        interval: Candle interval ("5minute", "15minute", "60minute", or "day").
        days: Optional lookback window in days (defaults to 5/10/30/180 based on interval). Max 365.
    """
    norm = paper.normalize_symbol(symbol)
    if interval not in INTERVAL_DAYS:
        raise ValueError(f"Unsupported interval '{interval}'. Use one of: {list(INTERVAL_DAYS)}.")
    lookback = int(days) if days is not None else INTERVAL_DAYS[interval]
    if lookback <= 0 or lookback > 365:
        raise ValueError("days must be between 1 and 365.")

    quotes = _safe_call(paper.fetch_quotes, [norm])
    q = quotes.get(norm)
    if not q or not q.get("instrument_token"):
        raise ValueError(f"Could not find instrument token for {norm}.")
    token = int(q["instrument_token"])

    end_dt = dt.datetime.now()
    start_dt = end_dt - dt.timedelta(days=lookback)
    raw = _safe_call(
        paper.run_kite_json,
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
        ],
    )
    candles_raw = raw.get("candles", []) if isinstance(raw, dict) else []
    parsed: list[dict[str, Any]] = []
    seen_times: set[str] = set()
    for row in candles_raw:
        if len(row) < 6:
            continue
        ts_str, o, h, l, c, vol = row[:6]
        t_val = str(ts_str)[:10] if interval == "day" else str(ts_str)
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
    return {
        "symbol": norm,
        "interval": interval,
        "lookback_days": lookback,
        "count": len(parsed),
        "candles": parsed,
    }


@mcp.tool()
def estimate_charges(
    symbol: str,
    side: Literal["BUY", "SELL"],
    qty: int,
    price: float | None = None,
) -> dict[str, Any]:
    """Estimate exact Zerodha CNC delivery charges (STT, stamp duty, GST, exchange/SEBI fees) before trading.

    Args:
        symbol: Symbol like "NIFTYBEES" or "NSE:INFY".
        side: "BUY" or "SELL".
        qty: Positive integer quantity.
        price: Optional simulated fill price. Defaults to live Kite LTP when omitted.
    """
    norm = paper.normalize_symbol(symbol)
    norm_side = side.upper()
    if norm_side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL.")
    if qty <= 0:
        raise ValueError("qty must be a positive integer.")

    if price is not None:
        if price <= 0:
            raise ValueError("price must be > 0.")
        fill_price = float(price)
        price_source = "limit_sim"
    else:
        fill_price = float(_safe_call(paper.fetch_ltps, [norm])[norm])
        price_source = "kite_ltp"

    charges_detail = _safe_call(paper.fetch_charges, norm, norm_side, qty, fill_price)
    total_charges = round(float(charges_detail.get("total", 0.0)), 2)
    gross = round(fill_price * qty, 2)
    net_total = round(gross + total_charges, 2) if norm_side == "BUY" else round(gross - total_charges, 2)
    return {
        "symbol": norm,
        "side": norm_side,
        "product": "CNC",
        "qty": qty,
        "price": round(fill_price, 2),
        "price_source": price_source,
        "gross": gross,
        "total_charges": total_charges,
        "net_total": net_total,
        "net_label": "total_debit" if norm_side == "BUY" else "net_proceeds",
        "charges_detail": charges_detail,
    }


@mcp.tool()
def place_paper_order(
    symbol: str,
    side: Literal["BUY", "SELL"],
    qty: int,
    price: float | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Place a SIMULATED CNC paper BUY or SELL order in paper_ledger.json (NEVER places a real order).

    Args:
        symbol: Symbol like "NIFTYBEES" or "NSE:INFY".
        side: "BUY" or "SELL".
        qty: Positive integer quantity.
        price: Optional simulated fill price (limit test). Omit to fill at live Kite LTP.
        note: Optional journal reason/note for this trade.
    """
    norm = paper.normalize_symbol(symbol)
    norm_side = side.upper()
    if norm_side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL.")
    if qty <= 0:
        raise ValueError("qty must be a positive integer.")

    if price is not None:
        if price <= 0:
            raise ValueError("price must be > 0.")
        fill_price = float(price)
        price_source = "limit_sim"
    else:
        fill_price = float(_safe_call(paper.fetch_ltps, [norm])[norm])
        price_source = "kite_ltp"

    charges_detail = _safe_call(paper.fetch_charges, norm, norm_side, qty, fill_price)
    charges = round(float(charges_detail.get("total", 0.0)), 2)
    gross = round(fill_price * qty, 2)

    with _lock:
        ledger = _load_ledger()
        holdings = ledger.setdefault("holdings", {})
        if norm_side == "BUY":
            total_cost = round(gross + charges, 2)
            if total_cost > ledger["cash"] + 1e-6:
                raise ValueError(
                    f"Insufficient virtual cash. Need ₹{total_cost:,.2f} "
                    f"(gross ₹{gross:,.2f} + charges ₹{charges:,.2f}), "
                    f"have ₹{ledger['cash']:,.2f}."
                )
            existing = holdings.get(norm, {"qty": 0, "avg_price": 0.0})
            new_qty = existing["qty"] + qty
            new_avg = ((existing["qty"] * existing["avg_price"]) + gross) / new_qty
            holdings[norm] = {"qty": new_qty, "avg_price": round(new_avg, 4)}
            ledger["cash"] = round(ledger["cash"] - total_cost, 2)
            realized = 0.0
            net = -total_cost
        else:
            existing = holdings.get(norm)
            if not existing or existing["qty"] < qty:
                owned = existing["qty"] if existing else 0
                raise ValueError(f"Insufficient holdings for {norm}. Own {owned}, tried to sell {qty}.")
            proceeds = round(gross - charges, 2)
            cost_basis = existing["avg_price"] * qty
            realized = round(gross - cost_basis - charges, 2)
            remaining = existing["qty"] - qty
            if remaining == 0:
                del holdings[norm]
            else:
                existing["qty"] = remaining
            ledger["cash"] = round(ledger["cash"] + proceeds, 2)
            ledger["realized_pnl"] = round(ledger["realized_pnl"] + realized, 2)
            net = proceeds

        ledger["total_charges"] = round(ledger["total_charges"] + charges, 2)
        trade = {
            "id": len(ledger["trades"]) + 1,
            "timestamp": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "side": norm_side,
            "product": "CNC",
            "symbol": norm,
            "qty": qty,
            "price": round(fill_price, 2),
            "price_source": price_source,
            "gross": gross,
            "charges": charges,
            "net": net,
            "realized_pnl": realized,
            "note": (note or "").strip(),
        }
        ledger["trades"].append(trade)
        _save_ledger(ledger)
        cash_after = ledger["cash"]

    return {
        "mode": "PAPER_TRADING",
        "trade": trade,
        "cash_after": round(cash_after, 2),
        "charges_detail": charges_detail,
    }


@mcp.tool()
def get_trade_history(
    limit: int | None = 50,
    symbol: str | None = None,
    side: Literal["BUY", "SELL"] | None = None,
) -> dict[str, Any]:
    """Read the simulated trade journal (newest first), optionally filtered by symbol, side, or limit."""
    with _lock:
        ledger = _load_ledger()
        trades = list(reversed(ledger.get("trades", [])))
    if symbol:
        norm = paper.normalize_symbol(symbol)
        trades = [t for t in trades if t.get("symbol") == norm]
    if side:
        norm_side = side.upper()
        trades = [t for t in trades if t.get("side") == norm_side]
    total_matching = len(trades)
    if limit is not None and limit > 0:
        trades = trades[:limit]
    return {"total_matching": total_matching, "returned": len(trades), "trades": trades}


@mcp.tool()
def get_watchlist() -> dict[str, Any]:
    """Get the current paper-kite watchlist with live quote snapshots."""
    with _lock:
        ledger = _load_ledger()
        wl = list(_ensure_watchlist(ledger))
    quotes = _safe_call(paper.fetch_quotes, wl) if wl else {}
    return {"count": len(wl), "watchlist": [_format_quote(sym, quotes.get(sym, {})) for sym in wl]}


@mcp.tool()
def manage_watchlist(action: Literal["add", "remove"], symbol: str) -> dict[str, Any]:
    """Add or remove an NSE/BSE symbol from the paper-kite watchlist.

    Args:
        action: "add" or "remove".
        symbol: Symbol like "SBIN", "GOLDBEES", or "BSE:TCS".
    """
    norm = paper.normalize_symbol(symbol)
    if action == "add":
        quotes = _safe_call(paper.fetch_quotes, [norm])
        if norm not in quotes or not isinstance(quotes[norm], dict):
            raise ValueError(f"Symbol {norm} not found via Kite CLI.")
    elif action != "remove":
        raise ValueError("action must be 'add' or 'remove'.")

    with _lock:
        ledger = _load_ledger()
        wl = _ensure_watchlist(ledger)
        changed = False
        if action == "add" and norm not in wl:
            wl.append(norm)
            changed = True
        elif action == "remove" and norm in wl:
            wl.remove(norm)
            changed = True
        if changed:
            _save_ledger(ledger)
        result_wl = list(wl)
    return {"action": action, "symbol": norm, "changed": changed, "watchlist": result_wl}


@mcp.tool()
def reset_paper_account(cash: float = 100_000.0, confirm: bool = False) -> dict[str, Any]:
    """Reset the virtual paper-trading ledger to a fresh starting cash balance.

    WARNING: Clears all virtual holdings and trade history. Requires confirm=True.
    """
    if not confirm:
        raise ValueError(
            "Reset aborted: pass confirm=True to confirm wiping virtual holdings and trade history."
        )
    if cash <= 0:
        raise ValueError("Starting cash must be > 0.")
    with _lock:
        ledger = _safe_call(paper.default_ledger, float(cash))
        ledger["watchlist"] = list(DEFAULT_WATCHLIST)
        _save_ledger(ledger)
    return {
        "mode": "PAPER_TRADING",
        "reset": True,
        "starting_cash": ledger["starting_cash"],
        "cash": ledger["cash"],
        "ledger_path": str(paper.LEDGER_PATH),
    }


@mcp.resource("paper-kite://portfolio", mime_type="application/json")
def resource_portfolio() -> str:
    """Live virtual portfolio summary, holdings, and watchlist quotes."""
    return json.dumps(_build_portfolio_state(), indent=2)


@mcp.resource("paper-kite://trades", mime_type="application/json")
def resource_trades() -> str:
    """Full simulated trade history (newest first)."""
    return json.dumps(get_trade_history(limit=None), indent=2)


@mcp.resource("paper-kite://watchlist", mime_type="application/json")
def resource_watchlist() -> str:
    """Current watchlist symbols with live quote snapshots."""
    return json.dumps(get_watchlist(), indent=2)


@mcp.prompt()
def portfolio_review() -> str:
    """Analyze the current paper-kite virtual portfolio, allocation, fees, and risks."""
    return (
        "Please call `get_portfolio_state` and `get_trade_history` on the paper-kite MCP server, "
        "then give me a concise review covering:\n"
        "1. Total equity, overall P&L (%), realized vs unrealized P&L, and cash vs invested split.\n"
        "2. Position sizing / concentration weights and top winners & losers.\n"
        "3. Total charges paid and fee drag % (highlighting ETF vs stock STT differences).\n"
        "4. Key risks or actionable paper-trading learning takeaways."
    )


@mcp.prompt()
def trade_checklist(symbol: str, side: str = "BUY") -> str:
    """Run a pre-trade checklist using live Kite data before simulating a paper order."""
    return (
        f"Before placing a simulated paper {side.upper()} for {symbol}, please:\n"
        f"1. Call `get_quotes` for ['{symbol}'] to inspect LTP, day range, prev close, and circuits.\n"
        f"2. Call `get_historical_candles` for '{symbol}' (interval='day', days=60) to summarize recent trend.\n"
        f"3. Call `get_portfolio_state` to check available cash, current holding qty, and weight.\n"
        f"4. Call `estimate_charges` for the proposed qty so we see exact Zerodha CNC fees.\n"
        "Summarize the setup clearly and ask me before calling `place_paper_order`."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the paper-kite MCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport mode (default: stdio for local LLM clients).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host for HTTP transports.")
    parser.add_argument("--port", type=int, default=8796, help="Port for HTTP transports.")
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
