#!/usr/bin/env python3
"""Local paper-trading simulator powered by read-only Zerodha Kite CLI data.

SAFETY: This script ONLY invokes read-only `kite` subcommands:
  - `kite market quote`
  - `kite market ltp`
  - `kite margins charges`
It can never place, modify, or cancel real orders on your Zerodha account.
"""

from __future__ import annotations

import argparse
import datetime as dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import config

config.load_all_env()
LEDGER_PATH = config.resolve_ledger_path()
DEFAULT_CASH = 100_000.0
IST_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))

_AUTH_ERROR_MARKERS = (
    "incorrect `api_key`",
    "access_token",
    "token is invalid",
    "tokenexception",
    "invalid token",
    "session expired",
    "not logged in",
    "not authenticated",
    "unauthorized",
    "kite auth login",
    "please login",
    "expired",
    "401",
    "403",
)


class KiteCLIError(RuntimeError):
    """Raised when a read-only `kite` CLI invocation fails."""


class KiteAuthError(KiteCLIError):
    """Raised when the local `kite` CLI session is missing or expired."""


def is_kite_auth_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _AUTH_ERROR_MARKERS)


def normalize_symbol(symbol: str) -> str:
    return config.validate_symbol(symbol)


def split_symbol(symbol: str) -> tuple[str, str]:
    norm = normalize_symbol(symbol)
    exchange, tradingsymbol = norm.split(":", 1)
    return exchange, tradingsymbol


def run_kite_json(args: list[str]) -> Any:
    """Invoke a read-only kite CLI command and parse its JSON output."""
    cmd = ["kite", *args, "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise KiteCLIError("error: `kite` CLI not found on PATH. Install it first.") from exc
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        full = f"error: kite command failed ({' '.join(cmd)}): {msg}"
        if is_kite_auth_error(msg):
            raise KiteAuthError(full)
        raise KiteCLIError(full)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise KiteCLIError(f"error: could not parse kite JSON output: {exc}\n{proc.stdout}") from exc


def _should_use_provider_override() -> bool:
    mode = os.environ.get("PAPER_DATA_PROVIDER", "").strip().lower()
    return mode in ("yahoo", "demo", "auto")


def fetch_ltps(symbols: list[str]) -> dict[str, float]:
    if not symbols:
        return {}
    norm = [normalize_symbol(s) for s in symbols]
    if _should_use_provider_override():
        return get_market_provider().fetch_ltps(norm)
    data = run_kite_json(["market", "ltp", *norm])
    result: dict[str, float] = {}
    for s in norm:
        entry = data.get(s)
        if not entry or "last_price" not in entry:
            sys.exit(f"error: no LTP returned for {s}. Check the symbol (e.g., NSE:INFY).")
        result[s] = float(entry["last_price"])
    return result


def fetch_quotes(symbols: list[str]) -> dict[str, dict[str, Any]]:
    norm = [normalize_symbol(s) for s in symbols]
    if _should_use_provider_override():
        return get_market_provider().fetch_quotes(norm)
    return run_kite_json(["market", "quote", *norm])


def get_market_provider() -> Any:
    """Return the configured MarketDataProvider from providers.py (auto/yahoo/demo/kite)."""
    import providers

    return providers.create_provider()


def fetch_charges(symbol: str, side: str, qty: int, price: float) -> dict[str, Any]:
    if _should_use_provider_override():
        return get_market_provider().fetch_charges(normalize_symbol(symbol), side, qty, price)
    exchange, tradingsymbol = split_symbol(symbol)
    order_obj = {
        "order_id": "paper-1",
        "exchange": exchange,
        "tradingsymbol": tradingsymbol,
        "transaction_type": side.upper(),
        "variety": "regular",
        "product": "CNC",
        "order_type": "MARKET",
        "quantity": qty,
        "average_price": round(price, 4),
    }
    data = run_kite_json(["margins", "charges", "--order", json.dumps(order_obj)])
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0].get("charges", {})
    return {}


def default_ledger(starting_cash: float) -> dict[str, Any]:
    return {
        "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "starting_cash": round(starting_cash, 2),
        "cash": round(starting_cash, 2),
        "realized_pnl": 0.0,
        "total_charges": 0.0,
        "holdings": {},
        "trades": [],
    }


def get_storage_backend() -> str:
    mode = os.environ.get("PAPER_STORAGE_BACKEND", "json").strip().lower()
    return "sqlite" if mode == "sqlite" else "json"


def _sqlite_db_path() -> Path:
    return LEDGER_PATH.with_suffix(".db")


def load_ledger() -> dict[str, Any]:
    if get_storage_backend() == "sqlite":
        import storage

        store = storage.LedgerStore(_sqlite_db_path())
        if not store.has_account():
            if LEDGER_PATH.exists():
                report = store.migrate_from_json(LEDGER_PATH, backup=True)
                print(
                    f"Migrated {report['trades']} trades to SQLite at {report['db_path']} "
                    f"(backup: {report['backup_path']})"
                )
            else:
                ledger = default_ledger(DEFAULT_CASH)
                store.save_ledger(ledger)
                print(f"Initialized new SQLite paper account with ₹{DEFAULT_CASH:,.2f} at {_sqlite_db_path()}")
                return ledger
        return store.load_ledger()

    if not LEDGER_PATH.exists():
        ledger = default_ledger(DEFAULT_CASH)
        save_ledger(ledger)
        print(f"Initialized new paper account with ₹{DEFAULT_CASH:,.2f} at {LEDGER_PATH}")
        return ledger
    with LEDGER_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_ledger(ledger: dict[str, Any]) -> None:
    """Atomically persist the ledger (JSON temp+fsync+replace, or SQLite transaction)."""
    if get_storage_backend() == "sqlite":
        import storage

        storage.LedgerStore(_sqlite_db_path()).save_ledger(ledger)
        return

    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(LEDGER_PATH.parent),
        prefix=f".{LEDGER_PATH.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ledger, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, LEDGER_PATH)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def fmt_inr(value: float) -> str:
    sign = "-" if value < 0 else ""
    return f"{sign}₹{abs(value):,.2f}"


def parse_trade_date(raw: str | None) -> tuple[str, bool]:
    """Parse an optional trade date (YYYY-MM-DD or ISO timestamp).

    Returns (iso_timestamp_ist, is_backdated). Rejects future dates.
    """
    now_ist = dt.datetime.now(IST_TZ)
    if raw is None or str(raw).strip() == "":
        return now_ist.isoformat(timespec="seconds"), False

    text = str(raw).strip()
    if len(text) == 10:
        try:
            d = dt.date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"Invalid trade date '{text}'. Use YYYY-MM-DD format.") from exc
        if d > now_ist.date():
            raise ValueError(f"Trade date '{text}' cannot be in the future (today is {now_ist.date().isoformat()}).")
        is_backdated = d < now_ist.date()
        ts = dt.datetime(d.year, d.month, d.day, 15, 30, 0, tzinfo=IST_TZ) if is_backdated else now_ist
        return ts.isoformat(timespec="seconds"), is_backdated

    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid trade timestamp '{text}'. Use YYYY-MM-DD or ISO-8601 format.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST_TZ)
    else:
        parsed = parsed.astimezone(IST_TZ)
    if parsed.date() > now_ist.date():
        raise ValueError(f"Trade date '{parsed.date().isoformat()}' cannot be in the future.")
    return parsed.isoformat(timespec="seconds"), parsed.date() < now_ist.date()


_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")


def _to_dec(val: Any, label: str = "value") -> Decimal:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"{label} must be a finite number.")
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not d.is_finite():
        raise ValueError(f"{label} must be finite (no NaN/Infinity).")
    return d


def _round2(d: Decimal) -> Decimal:
    return d.quantize(_Q2, rounding=ROUND_HALF_UP)


def _round4(d: Decimal) -> Decimal:
    return d.quantize(_Q4, rounding=ROUND_HALF_UP)


def validate_side(raw: Any) -> str:
    side = str(raw or "").strip().upper()
    if side not in ("BUY", "SELL"):
        raise ValueError(f"Unsupported trade side '{side}'. Must be BUY or SELL.")
    return side


def validate_qty(raw: Any, label: str = "Quantity") -> int:
    if isinstance(raw, bool) or raw is None or str(raw).strip() == "":
        raise ValueError(f"{label} must be a positive integer.")
    if isinstance(raw, int):
        qty = raw
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise ValueError(f"{label} must be a whole positive integer (got {raw}).")
        qty = int(raw)
    else:
        text = str(raw).strip()
        if not text.isdigit():
            raise ValueError(f"{label} must be a positive integer (got '{text}').")
        qty = int(text)
    if qty <= 0:
        raise ValueError(f"{label} must be greater than 0.")
    return qty


def validate_price(raw: Any, label: str = "Price") -> float:
    d = _to_dec(raw, label)
    if d <= 0:
        raise ValueError(f"{label} must be greater than 0.")
    return float(_round2(d))


def validate_charges(raw: Any, label: str = "Charges") -> float:
    d = _to_dec(raw, label)
    if d < 0:
        raise ValueError(f"{label} cannot be negative.")
    return float(_round2(d))


def recompute_ledger(ledger: dict[str, Any]) -> dict[str, Any]:
    """Chronologically replay all trades from starting_cash using Decimal math.

    Accounting policy (fee-inclusive weighted-average cost basis):
      - BUY:  total_cost = gross + charges. Cash decreases by total_cost.
              Holding cost basis increases by total_cost, so avg_price includes
              buy-side charges proportionally.
      - SELL: net_proceeds = gross - charges. Cost basis sold is allocated
              proportionally from remaining holding cost basis.
              realized_pnl = net_proceeds - cost_basis_sold.
      - Invariant after every trade:
              cash + sum(holding.cost_basis) == starting_cash + realized_pnl
    """
    starting_cash = _round2(_to_dec(ledger.get("starting_cash", DEFAULT_CASH), "starting_cash"))
    if starting_cash <= 0:
        raise ValueError("starting_cash must be greater than 0.")
    raw_trades = list(ledger.get("trades", []))
    indexed = sorted(
        enumerate(raw_trades),
        key=lambda pair: (str(pair[1].get("timestamp", "")), pair[0]),
    )

    cash = starting_cash
    realized_total = Decimal("0.00")
    charges_total = Decimal("0.00")
    holdings: dict[str, dict[str, Any]] = {}
    replayed: list[dict[str, Any]] = []

    for new_id, (_orig_idx, orig_trade) in enumerate(indexed, start=1):
        t = dict(orig_trade)
        sym = normalize_symbol(str(t["symbol"]))
        side = validate_side(t.get("side"))
        qty = validate_qty(t.get("qty"), "qty")
        price = _round2(_to_dec(t.get("price"), "price"))
        if price <= 0:
            raise ValueError("price must be greater than 0.")
        gross = _round2(_to_dec(t.get("gross", price * qty), "gross"))
        charges = _round2(_to_dec(t.get("charges", 0), "charges"))
        if charges < 0:
            raise ValueError("charges cannot be negative.")
        ts_label = str(t.get("timestamp", ""))[:10] or "unknown date"

        if side == "BUY":
            total_cost = _round2(gross + charges)
            if total_cost > cash + Decimal("0.0001"):
                raise ValueError(
                    f"Insufficient virtual cash on {ts_label} for {sym}. "
                    f"Need {fmt_inr(float(total_cost))} (gross {fmt_inr(float(gross))} + charges {fmt_inr(float(charges))}), "
                    f"have {fmt_inr(float(cash))}."
                )
            existing = holdings.get(sym, {"qty": 0, "cost_basis": Decimal("0.00")})
            new_qty = existing["qty"] + qty
            new_basis = _round2(existing["cost_basis"] + total_cost)
            holdings[sym] = {"qty": new_qty, "cost_basis": new_basis}
            cash = _round2(cash - total_cost)
            net = -total_cost
            realized = Decimal("0.00")
        else:
            existing = holdings.get(sym)
            if not existing or existing["qty"] < qty:
                owned = existing["qty"] if existing else 0
                raise ValueError(
                    f"Insufficient holdings for {sym} on {ts_label}. Own {owned}, tried to sell {qty}."
                )
            proceeds = _round2(gross - charges)
            if qty == existing["qty"]:
                sold_basis = existing["cost_basis"]
                del holdings[sym]
            else:
                sold_basis = _round2(existing["cost_basis"] * Decimal(qty) / Decimal(existing["qty"]))
                existing["qty"] -= qty
                existing["cost_basis"] = _round2(existing["cost_basis"] - sold_basis)
            realized = _round2(proceeds - sold_basis)
            cash = _round2(cash + proceeds)
            realized_total = _round2(realized_total + realized)
            net = proceeds

        charges_total = _round2(charges_total + charges)
        t["id"] = new_id
        t["symbol"] = sym
        t["side"] = side
        t["qty"] = qty
        t["price"] = float(price)
        t["gross"] = float(gross)
        t["charges"] = float(charges)
        t["net"] = float(net)
        t["realized_pnl"] = float(realized)
        replayed.append(t)

    serialized_holdings: dict[str, dict[str, Any]] = {}
    for sym, pos in holdings.items():
        q = pos["qty"]
        basis = pos["cost_basis"]
        serialized_holdings[sym] = {
            "qty": q,
            "avg_price": float(_round4(basis / Decimal(q))),
            "cost_basis": float(basis),
        }

    updated = dict(ledger)
    updated["starting_cash"] = float(starting_cash)
    updated["cash"] = float(cash)
    updated["realized_pnl"] = float(realized_total)
    updated["total_charges"] = float(charges_total)
    updated["holdings"] = serialized_holdings
    updated["trades"] = replayed
    return updated


def cmd_init(args: argparse.Namespace) -> None:
    if LEDGER_PATH.exists() and not args.force:
        sys.exit(
            f"Ledger already exists at {LEDGER_PATH}. "
            "Use `paper.py reset --yes` to wipe it and start fresh."
        )
    if args.cash <= 0:
        sys.exit("error: starting cash must be > 0")
    ledger = default_ledger(args.cash)
    save_ledger(ledger)
    print(f"Paper account initialized at {LEDGER_PATH} with {fmt_inr(ledger['starting_cash'])}.")


def cmd_reset(args: argparse.Namespace) -> None:
    if not args.yes:
        sys.exit("error: pass --yes to confirm resetting your paper trading ledger.")
    if args.cash <= 0:
        sys.exit("error: starting cash must be > 0")
    ledger = default_ledger(args.cash)
    save_ledger(ledger)
    print(f"Paper account reset at {LEDGER_PATH} with {fmt_inr(ledger['starting_cash'])}.")


def cmd_quote(args: argparse.Namespace) -> None:
    data = fetch_quotes(args.symbols)
    print(f"{'SYMBOL':<16} {'LTP':>12} {'OPEN':>12} {'HIGH':>12} {'LOW':>12} {'PREV CLOSE':>12} {'LAST TRADE'}")
    print("-" * 102)
    for sym in [normalize_symbol(s) for s in args.symbols]:
        q = data.get(sym)
        if not q:
            print(f"{sym:<16} (not found)")
            continue
        ohlc = q.get("ohlc", {})
        print(
            f"{sym:<16} "
            f"{q.get('last_price', 0):>12,.2f} "
            f"{ohlc.get('open', 0):>12,.2f} "
            f"{ohlc.get('high', 0):>12,.2f} "
            f"{ohlc.get('low', 0):>12,.2f} "
            f"{ohlc.get('close', 0):>12,.2f} "
            f"{q.get('last_trade_time', '')}"
        )


def cmd_buy(args: argparse.Namespace) -> None:
    if args.qty <= 0:
        sys.exit("error: quantity must be a positive integer.")
    sym = normalize_symbol(args.symbol)
    try:
        timestamp, is_backdated = parse_trade_date(getattr(args, "date", None))
    except ValueError as exc:
        sys.exit(f"error: {exc}")
    ledger = load_ledger()

    if args.price is not None:
        if args.price <= 0:
            sys.exit("error: price must be > 0.")
        price = float(args.price)
        price_source = "backdated_manual" if is_backdated else "manual"
    else:
        price = fetch_ltps([sym])[sym]
        price_source = "kite_ltp"

    gross = round(price * args.qty, 2)
    charges_detail = fetch_charges(sym, "BUY", args.qty, price)
    charges = round(float(charges_detail.get("total", 0.0)), 2)
    total_cost = round(gross + charges, 2)

    trade = {
        "id": len(ledger["trades"]) + 1,
        "timestamp": timestamp,
        "side": "BUY",
        "product": "CNC",
        "symbol": sym,
        "qty": args.qty,
        "price": round(price, 2),
        "price_source": price_source,
        "gross": gross,
        "charges": charges,
        "net": -total_cost,
        "realized_pnl": 0.0,
        "note": args.note or "",
    }
    if is_backdated:
        trade["backdated"] = True

    candidate = dict(ledger)
    candidate["trades"] = [*ledger.get("trades", []), trade]
    try:
        ledger = recompute_ledger(candidate)
    except ValueError as exc:
        sys.exit(f"error: {exc}")
    save_ledger(ledger)

    bd_tag = f" [BACKDATED {timestamp[:10]}]" if is_backdated else ""
    print(f"PAPER BUY  {args.qty} x {sym} @ {fmt_inr(price)} ({price_source}){bd_tag}")
    print(f"  Gross:   {fmt_inr(gross)}")
    print(f"  Charges: {fmt_inr(charges)} (Zerodha CNC estimate)")
    print(f"  Total:   {fmt_inr(total_cost)}")
    print(f"  Cash left: {fmt_inr(ledger['cash'])}")


def cmd_sell(args: argparse.Namespace) -> None:
    if args.qty <= 0:
        sys.exit("error: quantity must be a positive integer.")
    sym = normalize_symbol(args.symbol)
    try:
        timestamp, is_backdated = parse_trade_date(getattr(args, "date", None))
    except ValueError as exc:
        sys.exit(f"error: {exc}")
    ledger = load_ledger()

    if args.price is not None:
        if args.price <= 0:
            sys.exit("error: price must be > 0.")
        price = float(args.price)
        price_source = "backdated_manual" if is_backdated else "manual"
    else:
        price = fetch_ltps([sym])[sym]
        price_source = "kite_ltp"

    gross = round(price * args.qty, 2)
    charges_detail = fetch_charges(sym, "SELL", args.qty, price)
    charges = round(float(charges_detail.get("total", 0.0)), 2)
    proceeds = round(gross - charges, 2)

    trade = {
        "id": len(ledger["trades"]) + 1,
        "timestamp": timestamp,
        "side": "SELL",
        "product": "CNC",
        "symbol": sym,
        "qty": args.qty,
        "price": round(price, 2),
        "price_source": price_source,
        "gross": gross,
        "charges": charges,
        "net": proceeds,
        "realized_pnl": 0.0,
        "note": args.note or "",
    }
    if is_backdated:
        trade["backdated"] = True

    candidate = dict(ledger)
    candidate["trades"] = [*ledger.get("trades", []), trade]
    try:
        ledger = recompute_ledger(candidate)
    except ValueError as exc:
        sys.exit(f"error: {exc}")
    save_ledger(ledger)

    realized = next(
        (t["realized_pnl"] for t in ledger["trades"] if t["timestamp"] == timestamp and t["symbol"] == sym and t["side"] == "SELL" and t["qty"] == args.qty),
        0.0,
    )
    bd_tag = f" [BACKDATED {timestamp[:10]}]" if is_backdated else ""
    print(f"PAPER SELL {args.qty} x {sym} @ {fmt_inr(price)} ({price_source}){bd_tag}")
    print(f"  Gross:        {fmt_inr(gross)}")
    print(f"  Charges:      {fmt_inr(charges)} (Zerodha CNC estimate)")
    print(f"  Net proceeds: {fmt_inr(proceeds)}")
    print(f"  Realized P&L: {fmt_inr(realized)}")
    print(f"  Cash now:     {fmt_inr(ledger['cash'])}")


def cmd_portfolio(_args: argparse.Namespace) -> None:
    ledger = load_ledger()
    holdings = ledger["holdings"]
    ltps = fetch_ltps(list(holdings.keys())) if holdings else {}

    invested = 0.0
    market_val = 0.0
    unrealized = 0.0

    print(f"Paper Portfolio ({LEDGER_PATH.name})")
    print("=" * 86)
    if not holdings:
        print("No open holdings.")
    else:
        print(f"{'SYMBOL':<16} {'QTY':>6} {'AVG PRICE':>12} {'LTP':>12} {'CUR VALUE':>14} {'P&L':>12} {'%':>8}")
        print("-" * 86)
        for sym, pos in sorted(holdings.items()):
            qty = pos["qty"]
            avg = pos["avg_price"]
            ltp = ltps[sym]
            cost = qty * avg
            val = qty * ltp
            pnl = val - cost
            pct = (pnl / cost * 100.0) if cost else 0.0
            invested += cost
            market_val += val
            unrealized += pnl
            print(
                f"{sym:<16} {qty:>6} {avg:>12,.2f} {ltp:>12,.2f} "
                f"{val:>14,.2f} {pnl:>+12,.2f} {pct:>+7.2f}%"
            )
    print("-" * 86)
    total_equity = ledger["cash"] + market_val
    overall_pnl = total_equity - ledger["starting_cash"]
    overall_pct = (overall_pnl / ledger["starting_cash"] * 100.0) if ledger["starting_cash"] else 0.0

    print(f"Starting cash:   {fmt_inr(ledger['starting_cash'])}")
    print(f"Available cash:  {fmt_inr(ledger['cash'])}")
    print(f"Invested cost:   {fmt_inr(invested)}")
    print(f"Holdings value:  {fmt_inr(market_val)}")
    print(f"Unrealized P&L:  {fmt_inr(unrealized)}")
    print(f"Realized P&L:    {fmt_inr(ledger['realized_pnl'])}")
    print(f"Total charges:   {fmt_inr(ledger['total_charges'])}")
    print(f"Total equity:    {fmt_inr(total_equity)} ({overall_pnl:+,.2f} / {overall_pct:+.2f}%)")


def cmd_history(args: argparse.Namespace) -> None:
    ledger = load_ledger()
    trades = ledger["trades"]
    if not trades:
        print("No paper trades yet.")
        return
    if args.limit:
        trades = trades[-args.limit :]
    print(f"{'#':>3} {'TIMESTAMP':<20} {'SIDE':<5} {'SYMBOL':<14} {'QTY':>5} {'PRICE':>10} {'CHARGES':>9} {'REALIZED':>11} {'NOTE'}")
    print("-" * 100)
    for t in trades:
        ts = t["timestamp"].replace("T", " ")[:19]
        realized = f"{t['realized_pnl']:+,.2f}" if t["side"] == "SELL" else "-"
        print(
            f"{t['id']:>3} {ts:<20} {t['side']:<5} {t['symbol']:<14} "
            f"{t['qty']:>5} {t['price']:>10,.2f} {t['charges']:>9,.2f} {realized:>11} {t.get('note', '')}"
        )


def cmd_migrate_sqlite(args: argparse.Namespace) -> None:
    import storage

    src = Path(args.source) if args.source else LEDGER_PATH
    dst = Path(args.db) if args.db else src.with_suffix(".db")
    store = storage.LedgerStore(dst)
    report = store.migrate_from_json(src, backup=True)
    print(f"SQLite migration complete: {report['db_path']}")
    print(f"  Trades:    {report['trades']}")
    print(f"  Holdings:  {report['holdings']}")
    print(f"  Snapshots: {report['snapshots']}")
    if report.get("backup_path"):
        print(f"  Backup:    {report['backup_path']}")
    print("Set PAPER_STORAGE_BACKEND=sqlite to activate the SQLite backend.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Local paper-trading simulator using read-only Zerodha Kite CLI data."
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a new paper account")
    p_init.add_argument("--cash", type=float, default=DEFAULT_CASH, help="Starting virtual cash (INR)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing ledger")
    p_init.set_defaults(func=cmd_init)

    p_reset = sub.add_parser("reset", help="Reset the paper account")
    p_reset.add_argument("--cash", type=float, default=DEFAULT_CASH, help="Starting virtual cash (INR)")
    p_reset.add_argument("--yes", action="store_true", help="Confirm reset")
    p_reset.set_defaults(func=cmd_reset)

    p_quote = sub.add_parser("quote", help="Fetch live quote(s) via kite CLI")
    p_quote.add_argument("symbols", nargs="+", help="Symbols like INFY or NSE:NIFTYBEES")
    p_quote.set_defaults(func=cmd_quote)

    p_buy = sub.add_parser("buy", help="Simulate a CNC buy order")
    p_buy.add_argument("symbol", help="Symbol like INFY or NSE:NIFTYBEES")
    p_buy.add_argument("qty", type=int, help="Quantity of shares/units")
    p_buy.add_argument("--price", type=float, help="Override fill price (defaults to live kite LTP)")
    p_buy.add_argument("--date", help="Optional backdated trade date (YYYY-MM-DD, IST)")
    p_buy.add_argument("--note", help="Optional reason/note for the trade journal")
    p_buy.set_defaults(func=cmd_buy)

    p_sell = sub.add_parser("sell", help="Simulate a CNC sell order")
    p_sell.add_argument("symbol", help="Symbol like INFY or NSE:NIFTYBEES")
    p_sell.add_argument("qty", type=int, help="Quantity of shares/units")
    p_sell.add_argument("--price", type=float, help="Override fill price (defaults to live kite LTP)")
    p_sell.add_argument("--date", help="Optional backdated trade date (YYYY-MM-DD, IST)")
    p_sell.add_argument("--note", help="Optional reason/note for the trade journal")
    p_sell.set_defaults(func=cmd_sell)

    p_port = sub.add_parser("portfolio", help="Show virtual portfolio and live P&L")
    p_port.set_defaults(func=cmd_portfolio)

    p_hist = sub.add_parser("history", help="Show trade journal / history")
    p_hist.add_argument("--limit", type=int, help="Show last N trades")
    p_hist.set_defaults(func=cmd_history)

    p_mig = sub.add_parser("migrate-sqlite", help="Safely migrate paper_ledger.json to SQLite")
    p_mig.add_argument("--source", help="Path to source JSON ledger (defaults to LEDGER_PATH)")
    p_mig.add_argument("--db", help="Path to destination SQLite DB (defaults to <source>.db)")
    p_mig.set_defaults(func=cmd_migrate_sqlite)

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except KiteCLIError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
