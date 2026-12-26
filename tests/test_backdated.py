"""Tests for backdated investments across paper.py, server.py, and mcp_server.py."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

import mcp_server
import paper
import server


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ledger_file = tmp_path / "paper_ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", ledger_file)
    ledger = paper.default_ledger(100_000.0)
    paper.save_ledger(ledger)

    fake_candles = [
        {"time": "2026-10-01", "open": 248.0, "high": 252.0, "low": 247.0, "close": 250.0, "volume": 10000},
        {"time": "2026-10-02", "open": 251.0, "high": 256.0, "low": 250.0, "close": 255.0, "volume": 12000},
        {"time": "2026-10-05", "open": 256.0, "high": 261.0, "low": 254.0, "close": 260.0, "volume": 15000},
    ]

    monkeypatch.setattr(server, "get_candles_cached", lambda sym, interval: fake_candles)
    monkeypatch.setattr(
        server.PROVIDER,
        "fetch_charges",
        lambda sym, side, qty, price: {"total": round(price * qty * 0.001, 2), "transaction_tax": 0.0},
    )
    monkeypatch.setattr(
        paper,
        "fetch_charges",
        lambda sym, side, qty, price: {"total": round(price * qty * 0.001, 2), "transaction_tax": 0.0},
    )
    monkeypatch.setattr(
        paper,
        "fetch_ltps",
        lambda syms: {s: 300.0 for s in syms},
    )
    return ledger_file


def test_parse_trade_date_rejects_future():
    tomorrow = (dt.datetime.now(paper.IST_TZ).date() + dt.timedelta(days=1)).isoformat()
    with pytest.raises(ValueError, match="future"):
        paper.parse_trade_date(tomorrow)


def test_parse_trade_date_backdated_sets_ist_close():
    ts, is_bd = paper.parse_trade_date("2026-10-01")
    assert is_bd is True
    assert ts == "2026-10-01T15:30:00+05:30"


def test_backdated_buy_recomputes_later_sell_avg_and_pnl(isolated_env: Path):
    # First buy 10 @ 300 today
    res1 = server.execute_paper_order(
        {"symbol": "NSE:NIFTYBEES", "side": "BUY", "qty": 10, "price": 300.0, "order_type": "LIMIT_SIM"}
    )
    assert res1["trade"]["id"] == 1

    # Sell 10 @ 320 today -> fee-inclusive cost = 3003.00, net proceeds = 3196.80 -> realized = 193.80
    res2 = server.execute_paper_order(
        {"symbol": "NSE:NIFTYBEES", "side": "SELL", "qty": 10, "price": 320.0, "order_type": "LIMIT_SIM"}
    )
    assert res2["trade"]["realized_pnl"] == pytest.approx(193.80, abs=0.01)

    # Now insert a backdated BUY of 10 @ 250 on 2026-10-01 (earlier than both!)
    res3 = server.execute_paper_order(
        {
            "symbol": "NSE:NIFTYBEES",
            "side": "BUY",
            "qty": 10,
            "price": 250.0,
            "order_type": "MARKET",
            "trade_date": "2026-10-01",
            "note": "Earlier entry",
        }
    )
    assert res3["trade"]["backdated"] is True
    assert res3["trade"]["price_source"] == "backdated_manual"
    assert res3["trade"]["id"] == 1  # sorted first chronologically

    ledger = paper.load_ledger()
    assert len(ledger["trades"]) == 3
    assert [t["id"] for t in ledger["trades"]] == [1, 2, 3]
    # Fee-inclusive cost for 20 shares = 2502.50 + 3003.00 = 5505.50 -> avg_price = 275.275
    # Sell 10 @ 320 -> proceeds 3196.80 - sold basis 2752.75 = 444.05
    sell_trade = ledger["trades"][2]
    assert sell_trade["side"] == "SELL"
    assert sell_trade["realized_pnl"] == pytest.approx(444.05, abs=0.01)
    assert ledger["realized_pnl"] == pytest.approx(444.05, abs=0.01)
    assert ledger["holdings"]["NSE:NIFTYBEES"]["qty"] == 10
    assert ledger["holdings"]["NSE:NIFTYBEES"]["avg_price"] == pytest.approx(275.275, abs=0.01)


def test_backdated_sell_before_buy_rejected(isolated_env: Path):
    # Buy today
    server.execute_paper_order(
        {"symbol": "NSE:NIFTYBEES", "side": "BUY", "qty": 10, "price": 300.0, "order_type": "LIMIT_SIM"}
    )
    # Try to sell before owning it
    with pytest.raises(ValueError, match="Insufficient holdings"):
        server.execute_paper_order(
            {
                "symbol": "NSE:NIFTYBEES",
                "side": "SELL",
                "qty": 5,
                "price": 260.0,
                "order_type": "LIMIT_SIM",
                "trade_date": "2026-10-01",
            }
        )
    # Ledger remains untouched
    ledger = paper.load_ledger()
    assert len(ledger["trades"]) == 1
    assert ledger["holdings"]["NSE:NIFTYBEES"]["qty"] == 10


def test_backdated_order_auto_fills_historical_close_and_weekend_fallback(isolated_env: Path):
    # 2026-10-04 is Sunday -> falls back to 2026-10-02 close (255.0)
    hist = server.resolve_historical_price("NSE:NIFTYBEES", "2026-10-04")
    assert hist["exact_match"] is False
    assert hist["candle_date"] == "2026-10-02"
    assert hist["close"] == 255.0

    res = server.execute_paper_order(
        {"symbol": "NSE:NIFTYBEES", "side": "BUY", "qty": 4, "order_type": "MARKET", "trade_date": "2026-10-04"}
    )
    assert res["trade"]["price"] == 255.0
    assert res["trade"]["price_source"] == "historical_close"
    assert res["trade"]["backdated"] is True


def test_backdated_rejected_for_pending_limit_order(isolated_env: Path):
    with pytest.raises(ValueError, match="pending LIMIT"):
        server.execute_paper_order(
            {
                "symbol": "NSE:NIFTYBEES",
                "side": "BUY",
                "qty": 1,
                "price": 250.0,
                "order_type": "LIMIT",
                "trade_date": "2026-10-01",
            }
        )


def test_mcp_place_paper_order_backdated_dry_run_and_exec(isolated_env: Path):
    preview = mcp_server.place_paper_order(
        symbol="NSE:NIFTYBEES",
        side="BUY",
        qty=5,
        price=250.0,
        note="Backdated MCP test",
        dry_run=True,
        trade_date="2026-10-01",
    )
    assert preview["dry_run"] is True
    assert preview["projected_trade"]["backdated"] is True
    assert paper.load_ledger()["trades"] == []

    done = mcp_server.place_paper_order(
        symbol="NSE:NIFTYBEES",
        side="BUY",
        qty=5,
        price=250.0,
        note="Backdated MCP test",
        dry_run=False,
        trade_date="2026-10-01",
    )
    assert done["dry_run"] is False
    assert done["trade"]["backdated"] is True
    assert done["trade"]["timestamp"] == "2026-10-01T15:30:00+05:30"
    assert paper.load_ledger()["holdings"]["NSE:NIFTYBEES"]["qty"] == 5
