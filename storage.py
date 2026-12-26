"""SQLite persistence layer for paper-kite with safe JSON migration.

Uses Python's built-in sqlite3 module with WAL mode, foreign keys, and
explicit transactions. Preserves the exact dictionary contract of
paper_ledger.json so Web, CLI, and MCP can migrate incrementally without
breaking existing code or losing user data.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    created_at      TEXT NOT NULL,
    starting_cash   REAL NOT NULL CHECK (starting_cash > 0),
    cash            REAL NOT NULL CHECK (cash >= 0),
    realized_pnl    REAL NOT NULL DEFAULT 0.0,
    total_charges   REAL NOT NULL DEFAULT 0.0 CHECK (total_charges >= 0)
);

CREATE TABLE IF NOT EXISTS holdings (
    account_id  INTEGER NOT NULL DEFAULT 1,
    symbol      TEXT NOT NULL,
    qty         INTEGER NOT NULL CHECK (qty > 0),
    avg_price   REAL NOT NULL CHECK (avg_price >= 0),
    cost_basis  REAL NOT NULL DEFAULT 0.0 CHECK (cost_basis >= 0),
    PRIMARY KEY (account_id, symbol),
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY,
    account_id      INTEGER NOT NULL DEFAULT 1,
    timestamp       TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    product         TEXT NOT NULL DEFAULT 'CNC',
    qty             INTEGER NOT NULL CHECK (qty > 0),
    price           REAL NOT NULL CHECK (price > 0),
    price_source    TEXT NOT NULL DEFAULT '',
    gross           REAL NOT NULL CHECK (gross >= 0),
    charges         REAL NOT NULL DEFAULT 0.0 CHECK (charges >= 0),
    stt             REAL NOT NULL DEFAULT 0.0 CHECK (stt >= 0),
    net             REAL NOT NULL,
    realized_pnl    REAL NOT NULL DEFAULT 0.0,
    tag             TEXT NOT NULL DEFAULT '',
    note            TEXT NOT NULL DEFAULT '',
    backdated       INTEGER NOT NULL DEFAULT 0,
    extra_json      TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_trades_timestamp ON trades(timestamp);
CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol);

CREATE TABLE IF NOT EXISTS pending_orders (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_type  TEXT NOT NULL,
    qty         INTEGER NOT NULL CHECK (qty > 0),
    price       REAL NOT NULL CHECK (price > 0),
    note        TEXT NOT NULL DEFAULT '',
    tag         TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'PROCESSING', 'FILLED', 'REJECTED')),
    last_error  TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS watchlist (
    account_id  INTEGER NOT NULL DEFAULT 1,
    symbol      TEXT NOT NULL,
    position    INTEGER NOT NULL,
    PRIMARY KEY (account_id, symbol),
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    account_id  INTEGER NOT NULL DEFAULT 1,
    date        TEXT NOT NULL,
    equity      REAL NOT NULL,
    extra_json  TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (account_id, date),
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL
);
"""

_CORE_KEYS = frozenset(
    {
        "created_at",
        "starting_cash",
        "cash",
        "realized_pnl",
        "total_charges",
        "holdings",
        "trades",
        "pending_orders",
        "watchlist",
        "snapshots",
        "equity_snapshots",
    }
)


def _merge_snapshots(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    """Unify legacy `snapshots` and `equity_snapshots` by date, preserving extra fields."""
    by_date: dict[str, dict[str, Any]] = {}
    for key in ("equity_snapshots", "snapshots"):
        raw = ledger.get(key)
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, dict):
                continue
            d = str(item.get("date") or "")[:10]
            if not d:
                continue
            merged = dict(by_date.get(d, {}))
            merged.update(item)
            merged["date"] = d
            by_date[d] = merged
    return [by_date[d] for d in sorted(by_date)]


class LedgerStore:
    """Transactional SQLite store for the single-user paper-kite ledger."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA_SQL)
            now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            conn.execute(
                "INSERT OR IGNORE INTO schema_version(version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, now),
            )
        finally:
            conn.close()

    def has_account(self) -> bool:
        if not self.db_path.exists():
            return False
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='accounts'"
            ).fetchone()
            if not row:
                return False
            return conn.execute("SELECT 1 FROM accounts WHERE id = 1").fetchone() is not None
        finally:
            conn.close()

    def save_ledger(self, ledger: dict[str, Any]) -> None:
        """Persist the entire ledger atomically inside a single SQLite transaction."""
        self.init_schema()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            created_at = str(ledger.get("created_at") or dt.datetime.now().astimezone().isoformat(timespec="seconds"))
            starting_cash = float(ledger["starting_cash"])
            cash = float(ledger["cash"])
            realized_pnl = float(ledger.get("realized_pnl", 0.0))
            total_charges = float(ledger.get("total_charges", 0.0))

            conn.execute("DELETE FROM accounts WHERE id = 1")
            conn.execute(
                """
                INSERT INTO accounts (id, created_at, starting_cash, cash, realized_pnl, total_charges)
                VALUES (1, ?, ?, ?, ?, ?)
                """,
                (created_at, starting_cash, cash, realized_pnl, total_charges),
            )

            for sym, pos in (ledger.get("holdings") or {}).items():
                qty = int(pos["qty"])
                avg_price = float(pos.get("avg_price", 0.0))
                cost_basis = float(pos.get("cost_basis", round(qty * avg_price, 2)))
                conn.execute(
                    """
                    INSERT INTO holdings (account_id, symbol, qty, avg_price, cost_basis)
                    VALUES (1, ?, ?, ?, ?)
                    """,
                    (sym, qty, avg_price, cost_basis),
                )

            known_trade_keys = {
                "id",
                "timestamp",
                "symbol",
                "side",
                "product",
                "qty",
                "price",
                "price_source",
                "gross",
                "charges",
                "stt",
                "net",
                "realized_pnl",
                "tag",
                "note",
                "backdated",
            }
            for idx, t in enumerate(ledger.get("trades") or [], start=1):
                tid = int(t.get("id") or idx)
                extra = {k: v for k, v in t.items() if k not in known_trade_keys}
                conn.execute(
                    """
                    INSERT INTO trades (
                        id, account_id, timestamp, symbol, side, product, qty, price,
                        price_source, gross, charges, stt, net, realized_pnl, tag, note,
                        backdated, extra_json
                    )
                    VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        str(t.get("timestamp", "")),
                        str(t["symbol"]),
                        str(t["side"]).upper(),
                        str(t.get("product", "CNC")),
                        int(t["qty"]),
                        float(t["price"]),
                        str(t.get("price_source", "")),
                        float(t.get("gross", float(t["price"]) * int(t["qty"]))),
                        float(t.get("charges", 0.0)),
                        float(t.get("stt", 0.0)),
                        float(t.get("net", 0.0)),
                        float(t.get("realized_pnl", 0.0)),
                        str(t.get("tag", "")),
                        str(t.get("note", "")),
                        1 if t.get("backdated") else 0,
                        json.dumps(extra),
                    ),
                )

            for idx, o in enumerate(ledger.get("pending_orders") or [], start=1):
                conn.execute(
                    """
                    INSERT INTO pending_orders (
                        id, account_id, created_at, symbol, side, order_type, qty, price,
                        note, tag, status, last_error
                    )
                    VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(o.get("id") or idx),
                        str(o.get("created_at", "")),
                        str(o["symbol"]),
                        str(o["side"]).upper(),
                        str(o.get("order_type", "LIMIT")),
                        int(o["qty"]),
                        float(o["price"]),
                        str(o.get("note", "")),
                        str(o.get("tag", "")),
                        str(o.get("status", "OPEN")),
                        str(o.get("last_error", "")),
                    ),
                )

            for pos_idx, sym in enumerate(ledger.get("watchlist") or []):
                conn.execute(
                    "INSERT OR IGNORE INTO watchlist (account_id, symbol, position) VALUES (1, ?, ?)",
                    (str(sym), pos_idx),
                )

            for snap in _merge_snapshots(ledger):
                extra = {k: v for k, v in snap.items() if k not in ("date", "equity")}
                conn.execute(
                    """
                    INSERT INTO portfolio_snapshots (account_id, date, equity, extra_json)
                    VALUES (1, ?, ?, ?)
                    """,
                    (str(snap["date"]), float(snap.get("equity", 0.0)), json.dumps(extra)),
                )

            conn.execute("DELETE FROM settings")
            for k, v in ledger.items():
                if k in _CORE_KEYS:
                    continue
                conn.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?)",
                    (str(k), json.dumps(v)),
                )

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def load_ledger(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            acct = conn.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
            if acct is None:
                raise FileNotFoundError(f"No paper account found in SQLite DB at {self.db_path}")

            holdings: dict[str, dict[str, Any]] = {}
            for row in conn.execute("SELECT symbol, qty, avg_price, cost_basis FROM holdings WHERE account_id = 1 ORDER BY symbol"):
                holdings[row["symbol"]] = {
                    "qty": row["qty"],
                    "avg_price": row["avg_price"],
                    "cost_basis": row["cost_basis"],
                }

            trades: list[dict[str, Any]] = []
            for row in conn.execute("SELECT * FROM trades WHERE account_id = 1 ORDER BY id"):
                extra = json.loads(row["extra_json"] or "{}")
                t: dict[str, Any] = {
                    "id": row["id"],
                    "timestamp": row["timestamp"],
                    "symbol": row["symbol"],
                    "side": row["side"],
                    "product": row["product"],
                    "qty": row["qty"],
                    "price": row["price"],
                    "price_source": row["price_source"],
                    "gross": row["gross"],
                    "charges": row["charges"],
                    "stt": row["stt"],
                    "net": row["net"],
                    "realized_pnl": row["realized_pnl"],
                    "tag": row["tag"],
                    "note": row["note"],
                }
                if row["backdated"]:
                    t["backdated"] = True
                t.update(extra)
                trades.append(t)

            pending_orders: list[dict[str, Any]] = []
            for row in conn.execute("SELECT * FROM pending_orders WHERE account_id = 1 ORDER BY id"):
                po: dict[str, Any] = {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "symbol": row["symbol"],
                    "side": row["side"],
                    "order_type": row["order_type"],
                    "qty": row["qty"],
                    "price": row["price"],
                    "note": row["note"],
                    "tag": row["tag"],
                    "status": row["status"],
                }
                if row["last_error"]:
                    po["last_error"] = row["last_error"]
                pending_orders.append(po)

            watchlist = [
                row["symbol"]
                for row in conn.execute("SELECT symbol FROM watchlist WHERE account_id = 1 ORDER BY position")
            ]

            snapshots: list[dict[str, Any]] = []
            for row in conn.execute("SELECT date, equity, extra_json FROM portfolio_snapshots WHERE account_id = 1 ORDER BY date"):
                s = json.loads(row["extra_json"] or "{}")
                s["date"] = row["date"]
                s["equity"] = row["equity"]
                snapshots.append(s)

            ledger: dict[str, Any] = {
                "created_at": acct["created_at"],
                "starting_cash": acct["starting_cash"],
                "cash": acct["cash"],
                "realized_pnl": acct["realized_pnl"],
                "total_charges": acct["total_charges"],
                "holdings": holdings,
                "trades": trades,
            }
            if pending_orders:
                ledger["pending_orders"] = pending_orders
            if watchlist:
                ledger["watchlist"] = watchlist
            if snapshots:
                ledger["snapshots"] = snapshots

            for row in conn.execute("SELECT key, value_json FROM settings"):
                ledger[row["key"]] = json.loads(row["value_json"])

            return ledger
        finally:
            conn.close()

    def migrate_from_json(self, json_path: Path, *, backup: bool = True) -> dict[str, Any]:
        """Safely import an existing paper_ledger.json into SQLite without modifying the source JSON."""
        src = Path(json_path)
        if not src.exists():
            raise FileNotFoundError(f"Source JSON ledger not found: {src}")
        if self.has_account():
            raise FileExistsError(
                f"SQLite database {self.db_path} already contains an account. Refusing to overwrite."
            )

        with src.open("r", encoding="utf-8") as f:
            raw_ledger = json.load(f)
        if not isinstance(raw_ledger, dict):
            raise ValueError("Source ledger JSON must be an object.")

        backup_path: Path | None = None
        if backup:
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
            backup_path = src.with_name(f"{src.stem}.pre-sqlite-{stamp}.json")
            shutil.copy2(src, backup_path)

        self.save_ledger(raw_ledger)
        imported = self.load_ledger()

        # Verify record counts and key accounting totals
        if len(imported.get("trades", [])) != len(raw_ledger.get("trades", [])):
            raise RuntimeError("SQLite migration verification failed: trade count mismatch.")
        if len(imported.get("holdings", {})) != len(raw_ledger.get("holdings", {})):
            raise RuntimeError("SQLite migration verification failed: holdings count mismatch.")
        if abs(float(imported["cash"]) - float(raw_ledger["cash"])) > 0.01:
            raise RuntimeError("SQLite migration verification failed: cash total mismatch.")
        if abs(float(imported["starting_cash"]) - float(raw_ledger["starting_cash"])) > 0.01:
            raise RuntimeError("SQLite migration verification failed: starting_cash mismatch.")

        return {
            "db_path": str(self.db_path),
            "source_json": str(src),
            "backup_path": str(backup_path) if backup_path else None,
            "trades": len(imported.get("trades", [])),
            "holdings": len(imported.get("holdings", {})),
            "snapshots": len(imported.get("snapshots", [])),
        }

    def export_json(self) -> dict[str, Any]:
        """Export the current SQLite ledger in the canonical JSON backup format."""
        return self.load_ledger()
