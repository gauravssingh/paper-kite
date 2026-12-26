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
import collections
import contextlib
import datetime as dt
import hmac
import json
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

import paper

DEFAULT_MCP_ENV_FILE = Path.home() / ".config" / "paper-kite" / "mcp.env"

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
        "(paper_ledger.json). Use get_quotes / get_historical_candles / get_portfolio_snapshot_metrics / "
        "estimate_charges, and preview with place_paper_order(..., dry_run=True) before executing. "
        "Only call reset_paper_account(confirm=True) when the user explicitly asks to wipe and reset."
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
def get_portfolio_snapshot_metrics(concentration_threshold_pct: float = 25.0) -> dict[str, Any]:
    """Compute portfolio risk, diversification, fee drag, win/loss, and equity-curve metrics.

    Also records today's equity snapshot in paper_ledger.json so max drawdown,
    volatility, and Sharpe ratio build automatically over time.

    Args:
        concentration_threshold_pct: Flag any holding whose weight >= this % of total equity (default 25.0).
    """
    if concentration_threshold_pct <= 0 or concentration_threshold_pct > 100:
        raise ValueError("concentration_threshold_pct must be between 0 and 100.")

    state = _build_portfolio_state()
    summary = state["summary"]
    holdings = state["holdings"]
    total_equity = float(summary["total_equity"])
    starting_cash = float(summary["starting_cash"])

    today = dt.date.today().isoformat()
    with _lock:
        ledger = _load_ledger()
        trades = list(ledger.get("trades", []))
        snapshots: list[dict[str, Any]] = list(ledger.get("snapshots") or ledger.get("equity_snapshots") or [])
        updated = False
        if snapshots and snapshots[-1].get("date") == today:
            if abs(float(snapshots[-1].get("equity", 0.0)) - total_equity) >= 0.01:
                snapshots[-1] = {
                    "date": today,
                    "equity": total_equity,
                    "cash": float(summary["cash"]),
                    "holdings_value": float(summary["holdings_value"]),
                }
                updated = True
        else:
            snapshots.append(
                {
                    "date": today,
                    "equity": total_equity,
                    "cash": float(summary["cash"]),
                    "holdings_value": float(summary["holdings_value"]),
                }
            )
            updated = True
        if updated:
            ledger["snapshots"] = snapshots[-365:]
            _save_ledger(ledger)

    # Concentration & diversification (weights across total equity)
    weights = sorted((float(h["weight_pct"]) for h in holdings), reverse=True)
    top1_weight = round(weights[0], 2) if weights else 0.0
    top3_weight = round(sum(weights[:3]), 2) if weights else 0.0
    hhi = round(sum((w / 100.0) ** 2 for w in weights), 4)
    warnings: list[dict[str, Any]] = []
    for h in holdings:
        if float(h["weight_pct"]) >= concentration_threshold_pct:
            warnings.append(
                {
                    "type": "CONCENTRATION_RISK",
                    "symbol": h["symbol"],
                    "weight_pct": h["weight_pct"],
                    "threshold_pct": concentration_threshold_pct,
                    "message": (
                        f"{h['symbol']} is {h['weight_pct']:.2f}% of total equity "
                        f"(threshold: {concentration_threshold_pct:.1f}%)."
                    ),
                }
            )

    # Closed trade performance stats
    sells = [t for t in trades if t.get("side") == "SELL"]
    gains = [float(t["realized_pnl"]) for t in sells if float(t.get("realized_pnl", 0.0)) > 0]
    losses = [float(t["realized_pnl"]) for t in sells if float(t.get("realized_pnl", 0.0)) < 0]
    gross_profit = sum(gains)
    gross_loss = abs(sum(losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (None if not gains else 999.0)

    # Equity curve drawdown / volatility / Sharpe
    curve = [starting_cash, *[float(s["equity"]) for s in snapshots if s.get("equity")]]
    peak = curve[0]
    max_drawdown_pct = 0.0
    for val in curve:
        if val > peak:
            peak = val
        if peak > 0:
            dd = ((peak - val) / peak) * 100.0
            if dd > max_drawdown_pct:
                max_drawdown_pct = dd

    daily_returns: list[float] = []
    for i in range(1, len(snapshots)):
        prev_eq = float(snapshots[i - 1].get("equity", 0.0))
        cur_eq = float(snapshots[i].get("equity", 0.0))
        if prev_eq > 0:
            daily_returns.append((cur_eq - prev_eq) / prev_eq)

    daily_vol_pct: float | None = None
    annualized_vol_pct: float | None = None
    sharpe_ratio: float | None = None
    if len(daily_returns) >= 2:
        mean_r = sum(daily_returns) / len(daily_returns)
        var = sum((r - mean_r) ** 2 for r in daily_returns) / (len(daily_returns) - 1)
        std_r = math.sqrt(var)
        daily_vol_pct = round(std_r * 100.0, 3)
        annualized_vol_pct = round(std_r * math.sqrt(252) * 100.0, 2)
        if std_r > 0:
            sharpe_ratio = round((mean_r / std_r) * math.sqrt(252), 2)

    cash_pct = round((float(summary["cash"]) / total_equity) * 100.0, 2) if total_equity else 0.0
    invested_pct = round(max(0.0, 100.0 - cash_pct), 2) if total_equity else 0.0
    avg_charge = round(float(summary["total_charges"]) / len(trades), 2) if trades else 0.0

    return {
        "mode": "PAPER_TRADING",
        "as_of_date": today,
        "summary": {
            "total_equity": total_equity,
            "starting_cash": starting_cash,
            "overall_pnl": summary["overall_pnl"],
            "overall_pnl_pct": summary["overall_pnl_pct"],
            "cash_pct": cash_pct,
            "invested_pct": invested_pct,
            "fee_drag_pct": summary["fee_drag_pct"],
            "total_charges": summary["total_charges"],
            "avg_charge_per_trade": avg_charge,
        },
        "risk_and_diversification": {
            "open_positions": len(holdings),
            "top_1_weight_pct": top1_weight,
            "top_3_weight_pct": top3_weight,
            "hhi_index": hhi,
            "concentration_threshold_pct": concentration_threshold_pct,
            "warnings": warnings,
        },
        "equity_curve_metrics": {
            "snapshot_count": len(snapshots),
            "max_drawdown_pct": round(max_drawdown_pct, 2),
            "daily_volatility_pct": daily_vol_pct,
            "annualized_volatility_pct": annualized_vol_pct,
            "sharpe_ratio_annualized": sharpe_ratio,
        },
        "trade_performance": {
            "total_trades": len(trades),
            "closed_sells": len(sells),
            "winning_sells": len(gains),
            "losing_sells": len(losses),
            "win_rate_pct": summary["win_rate_pct"],
            "avg_win": round(gross_profit / len(gains), 2) if gains else None,
            "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
            "largest_win": round(max(gains), 2) if gains else None,
            "largest_loss": round(min(losses), 2) if losses else None,
            "profit_factor": profit_factor,
        },
    }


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

    if paper._should_use_provider_override():
        parsed = _safe_call(paper.get_market_provider().fetch_candles, norm, interval)
        return {
            "symbol": norm,
            "interval": interval,
            "lookback_days": lookback,
            "count": len(parsed),
            "candles": parsed,
        }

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
    dry_run: bool = False,
    trade_date: str | None = None,
) -> dict[str, Any]:
    """Place a SIMULATED CNC paper BUY or SELL order in paper_ledger.json (NEVER places a real order).

    Pass dry_run=True to validate and preview exact charges, cash_after, new average price,
    estimated realized P&L, and post-trade weight without modifying paper_ledger.json.

    Args:
        symbol: Symbol like "NIFTYBEES" or "NSE:INFY".
        side: "BUY" or "SELL".
        qty: Positive integer quantity.
        price: Optional simulated fill price (limit test). Omit to fill at live Kite LTP (or historical close when trade_date is in the past).
        note: Optional journal reason/note for this trade.
        dry_run: When True, simulate & return preview only without saving to the ledger.
        trade_date: Optional backdated trade date in YYYY-MM-DD (IST) format. Replays the ledger chronologically.
    """
    norm = paper.normalize_symbol(symbol)
    norm_side = paper.validate_side(side)
    qty = paper.validate_qty(qty, "qty")

    timestamp, is_backdated = paper.parse_trade_date(trade_date)

    if price is not None:
        fill_price = paper.validate_price(price, "price")
        price_source = "backdated_manual" if is_backdated else "limit_sim"
    elif is_backdated:
        target_day = timestamp[:10]
        hist = get_historical_candles(norm, interval="day", days=365)
        candles = hist.get("candles") or []
        exact = next((c for c in candles if str(c.get("time", ""))[:10] == target_day), None)
        if exact:
            fill_price = float(exact["close"])
        else:
            prior = [c for c in candles if str(c.get("time", ""))[:10] <= target_day]
            if not prior:
                raise ValueError(f"No historical price found for {norm} on or before {target_day}. Pass price explicitly.")
            fill_price = float(prior[-1]["close"])
        price_source = "historical_close"
    else:
        fill_price = float(_safe_call(paper.fetch_ltps, [norm])[norm])
        price_source = "kite_ltp"

    charges_detail = _safe_call(paper.fetch_charges, norm, norm_side, qty, fill_price)
    charges = round(float(charges_detail.get("total", 0.0)), 2)
    gross = round(fill_price * qty, 2)
    net = -round(gross + charges, 2) if norm_side == "BUY" else round(gross - charges, 2)

    with _lock:
        ledger = _load_ledger()
        trade_stub: dict[str, Any] = {
            "id": len(ledger.get("trades", [])) + 1,
            "timestamp": timestamp,
            "side": norm_side,
            "product": "CNC",
            "symbol": norm,
            "qty": qty,
            "price": round(fill_price, 2),
            "price_source": price_source,
            "gross": gross,
            "charges": charges,
            "net": net,
            "realized_pnl": 0.0,
            "note": (note or "").strip(),
            "_is_new_trade": True,
        }
        if is_backdated:
            trade_stub["backdated"] = True

        candidate = dict(ledger)
        candidate["trades"] = [*ledger.get("trades", []), trade_stub]
        updated = paper.recompute_ledger(candidate)

        trade: dict[str, Any] = trade_stub
        for t in updated["trades"]:
            if t.pop("_is_new_trade", False):
                trade = dict(t)

        pos = updated["holdings"].get(norm, {"qty": 0, "avg_price": 0.0})
        new_qty = int(pos["qty"])
        new_avg = float(pos["avg_price"])
        cash_after = float(updated["cash"])

        if not dry_run:
            _save_ledger(updated)

    if dry_run:
        return {
            "mode": "PAPER_TRADING",
            "dry_run": True,
            "message": "Preview only — paper_ledger.json was NOT modified. Call again with dry_run=False to execute.",
            "projected_trade": trade,
            "projected_position": {
                "symbol": norm,
                "qty_after": new_qty,
                "avg_price_after": round(new_avg, 2),
            },
            "cash_after": round(cash_after, 2),
            "charges_detail": charges_detail,
        }

    return {
        "mode": "PAPER_TRADING",
        "dry_run": False,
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


def load_mcp_env_file(path: Path | None = None) -> None:
    """Load KEY=VALUE pairs from ~/.config/paper-kite/mcp.env without overwriting existing env vars."""
    env_path = path or Path(os.environ.get("PAPER_KITE_MCP_ENV_FILE", str(DEFAULT_MCP_ENV_FILE)))
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


class _McpHttpAuthWrapper:
    """ASGI wrapper enforcing /healthz, bearer token on /mcp, secret path /mcp/<secret>, host check & rate limit."""

    def __init__(
        self,
        inner_app: Any,
        *,
        bearer_token: str = "",
        secret_path_token: str = "",
        public_host: str = "",
        rate_limit_per_min: int = 60,
        trust_cf_proxy: bool = False,
        max_rate_limit_entries: int = 4096,
    ) -> None:
        self.inner = inner_app
        self.bearer_token = bearer_token.strip()
        self.secret_path_token = (secret_path_token or bearer_token).strip()
        self.public_host = public_host.strip().lower().split(":", 1)[0]
        self.rate_limit_per_min = max(1, int(rate_limit_per_min))
        self.trust_cf_proxy = bool(trust_cf_proxy)
        self.max_rate_limit_entries = max(64, int(max_rate_limit_entries))
        self._hits: dict[str, collections.deque[float]] = collections.defaultdict(collections.deque)
        self._rate_lock = threading.Lock()

    def _allow_ip(self, ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._rate_lock:
            if len(self._hits) >= self.max_rate_limit_entries and ip not in self._hits:
                stale = [k for k, d in self._hits.items() if not d or d[-1] < cutoff]
                for k in stale:
                    del self._hits[k]
                if len(self._hits) >= self.max_rate_limit_entries:
                    oldest_key = min(self._hits, key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0)
                    del self._hits[oldest_key]
            dq = self._hits[ip]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self.rate_limit_per_min:
                return False
            dq.append(now)
            return True

    @staticmethod
    def _headers_map(scope: dict[str, Any]) -> dict[str, str]:
        return {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in (scope.get("headers") or [])
        }

    @staticmethod
    async def _send_json(send: Any, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(raw)).encode("latin-1")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": raw})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.inner(scope, receive, send)
            return

        path = str(scope.get("path") or "/")
        headers = self._headers_map(scope)

        # Public health check (no secrets returned)
        if path == "/healthz":
            await self._send_json(send, 200, {"ok": True, "app": "paper-kite-mcp", "mode": "PAPER_TRADING"})
            return

        # Optional public hostname restriction
        if self.public_host:
            req_host = headers.get("host", "").strip().lower().split(":", 1)[0]
            if req_host not in {self.public_host, "127.0.0.1", "localhost"}:
                await self._send_json(send, 403, {"error": "Host not allowed"})
                return

        client_ip = (
            headers.get("cf-connecting-ip")
            if self.trust_cf_proxy and headers.get("cf-connecting-ip")
            else (scope.get("client")[0] if scope.get("client") else "unknown")
        )
        if not self._allow_ip(client_ip):
            await self._send_json(send, 429, {"error": "Rate limit exceeded"})
            return

        # Route 1: Secret path /mcp/<secret> (for ChatGPT / web LLM connectors without custom headers)
        if path.startswith("/mcp/"):
            candidate = path[len("/mcp/") :].strip("/")
            if not self.secret_path_token or not hmac.compare_digest(candidate, self.secret_path_token):
                await self._send_json(send, 404, {"error": "Not found"})
                return
            rewritten = dict(scope)
            rewritten["path"] = "/mcp"
            rewritten["raw_path"] = b"/mcp"
            await self.inner(rewritten, receive, send)
            return

        # Route 2: Bearer-token /mcp (fail closed when bearer token is not configured)
        if path == "/mcp":
            if not self.bearer_token:
                await self._send_json(send, 401, {"error": "MCP HTTP authentication is not configured"})
                return
            auth = headers.get("authorization", "")
            if not auth.lower().startswith("bearer "):
                await self._send_json(send, 401, {"error": "Missing bearer token"})
                return
            provided = auth[7:].strip()
            if not hmac.compare_digest(provided, self.bearer_token):
                await self._send_json(send, 401, {"error": "Invalid bearer token"})
                return
            await self.inner(scope, receive, send)
            return

        await self._send_json(send, 404, {"error": "Not found"})


def build_http_app(
    *,
    bearer_token: str | None = None,
    secret_path_token: str | None = None,
    public_host: str | None = None,
    rate_limit_per_min: int | None = None,
    trust_cf_proxy: bool | None = None,
) -> _McpHttpAuthWrapper:
    """Build the authenticated Streamable HTTP ASGI app (safe behind Cloudflare Tunnel)."""
    load_mcp_env_file()
    token = os.environ.get("PAPER_KITE_MCP_TOKEN", "") if bearer_token is None else bearer_token
    secret = (
        os.environ.get("PAPER_KITE_MCP_SECRET_PATH", "")
        if secret_path_token is None
        else secret_path_token
    )
    pub_host = (
        os.environ.get("PAPER_KITE_PUBLIC_MCP_HOST", "") if public_host is None else public_host
    )
    rate_lim = (
        int(os.environ.get("PAPER_KITE_MCP_RATE_LIMIT", "60"))
        if rate_limit_per_min is None
        else rate_limit_per_min
    )
    trust_cf = (
        os.environ.get("PAPER_KITE_MCP_TRUST_CF_PROXY", "").strip().lower() in ("1", "true", "yes")
        if trust_cf_proxy is None
        else bool(trust_cf_proxy)
    )
    inner = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return _McpHttpAuthWrapper(
        inner,
        bearer_token=token,
        secret_path_token=secret,
        public_host=pub_host,
        rate_limit_per_min=rate_lim,
        trust_cf_proxy=trust_cf,
    )


def main() -> None:
    load_mcp_env_file()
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
    elif args.transport == "streamable-http":
        import uvicorn

        app = build_http_app()
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
