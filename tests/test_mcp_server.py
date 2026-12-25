"""Tests for paper-kite MCP server (all kite CLI calls mocked)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

import mcp_server
import paper


FAKE_QUOTES: dict[str, dict[str, Any]] = {
    "NSE:NIFTYBEES": {
        "last_price": 290.0,
        "ohlc": {"open": 288.0, "high": 291.5, "low": 287.0, "close": 289.0},
        "volume": 123456,
        "upper_circuit_limit": 317.9,
        "lower_circuit_limit": 260.1,
        "last_trade_time": "2026-12-25 15:29:59",
        "instrument_token": 2707457,
    },
    "NSE:INFY": {
        "last_price": 1500.0,
        "ohlc": {"open": 1490.0, "high": 1510.0, "low": 1485.0, "close": 1495.0},
        "volume": 987654,
        "upper_circuit_limit": 1644.5,
        "lower_circuit_limit": 1345.5,
        "last_trade_time": "2026-12-25 15:29:59",
        "instrument_token": 408065,
    },
}


@pytest.fixture()
def isolated_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ledger_file = tmp_path / "paper_ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", ledger_file)

    def fake_quotes(symbols: list[str]) -> dict[str, dict[str, Any]]:
        return {s: FAKE_QUOTES[s] for s in symbols if s in FAKE_QUOTES}

    def fake_ltps(symbols: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in symbols:
            if s not in FAKE_QUOTES:
                raise SystemExit(f"error: no LTP returned for {s}")
            out[s] = FAKE_QUOTES[s]["last_price"]
        return out

    def fake_charges(symbol: str, side: str, qty: int, price: float) -> dict[str, Any]:
        gross = qty * price
        stt = round(gross * (0.00001 if "BEES" in symbol else 0.001), 2)
        return {"stt": stt, "brokerage": 0.0, "total": stt}

    def fake_kite_json(args: list[str]) -> Any:
        if args[:2] == ["historical", "candles"]:
            return {
                "candles": [
                    ["2026-12-23T00:00:00+0530", 285.0, 288.0, 284.0, 287.0, 10000],
                    ["2026-12-24T00:00:00+0530", 287.0, 290.0, 286.5, 289.0, 12000],
                    ["2026-12-25T00:00:00+0530", 288.0, 291.5, 287.0, 290.0, 15000],
                ]
            }
        raise AssertionError(f"Unexpected kite args: {args}")

    monkeypatch.setattr(paper, "fetch_quotes", fake_quotes)
    monkeypatch.setattr(paper, "fetch_ltps", fake_ltps)
    monkeypatch.setattr(paper, "fetch_charges", fake_charges)
    monkeypatch.setattr(paper, "run_kite_json", fake_kite_json)
    return ledger_file


def test_mcp_registers_tools_resources_prompts():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    tool_names = {t.name for t in tools}
    assert {
        "get_portfolio_state",
        "get_quotes",
        "get_ltp",
        "get_historical_candles",
        "estimate_charges",
        "place_paper_order",
        "get_trade_history",
        "get_watchlist",
        "manage_watchlist",
        "reset_paper_account",
    }.issubset(tool_names)

    resources = asyncio.run(mcp_server.mcp.list_resources())
    uris = {str(r.uri) for r in resources}
    assert {"paper-kite://portfolio", "paper-kite://trades", "paper-kite://watchlist"}.issubset(uris)

    prompts = asyncio.run(mcp_server.mcp.list_prompts())
    prompt_names = {p.name for p in prompts}
    assert {"portfolio_review", "trade_checklist"}.issubset(prompt_names)


def test_quotes_ltp_and_candles(isolated_ledger: Path):
    q = mcp_server.get_quotes(["niftybees", "NSE:MISSING"])
    assert q["count"] == 2
    assert len(q["quotes"]) == 1
    assert q["quotes"][0]["symbol"] == "NSE:NIFTYBEES"
    assert q["quotes"][0]["change"] == 1.0
    assert q["missing"] == ["NSE:MISSING"]

    ltps = mcp_server.get_ltp(["INFY"])
    assert ltps == {"NSE:INFY": 1500.0}

    with pytest.raises(ValueError, match="no LTP returned"):
        mcp_server.get_ltp(["UNKNOWN"])

    c = mcp_server.get_historical_candles("NIFTYBEES", interval="day", days=10)
    assert c["symbol"] == "NSE:NIFTYBEES"
    assert c["count"] == 3
    assert c["candles"][-1]["close"] == 290.0


def test_estimate_buy_sell_history_and_portfolio(isolated_ledger: Path):
    est = mcp_server.estimate_charges("NIFTYBEES", "BUY", 10)
    assert est["price"] == 290.0
    assert est["gross"] == 2900.0
    assert est["net_label"] == "total_debit"

    buy_res = mcp_server.place_paper_order("NIFTYBEES", "BUY", 10, note="Core ETF")
    assert buy_res["trade"]["side"] == "BUY"
    assert buy_res["trade"]["qty"] == 10
    assert buy_res["cash_after"] < 100_000.0

    sell_res = mcp_server.place_paper_order("NIFTYBEES", "SELL", 4, price=300.0, note="Trim")
    assert sell_res["trade"]["side"] == "SELL"
    assert sell_res["trade"]["price_source"] == "limit_sim"
    assert sell_res["trade"]["realized_pnl"] > 0

    state = mcp_server.get_portfolio_state()
    assert state["summary"]["open_positions"] == 1
    assert state["summary"]["closed_sells"] == 1
    assert state["summary"]["winning_sells"] == 1
    assert state["summary"]["win_rate_pct"] == 100.0
    assert state["holdings"][0]["symbol"] == "NSE:NIFTYBEES"
    assert state["holdings"][0]["qty"] == 6
    assert state["holdings"][0]["weight_pct"] > 0

    hist = mcp_server.get_trade_history(limit=1, side="SELL")
    assert hist["total_matching"] == 1
    assert hist["returned"] == 1
    assert hist["trades"][0]["note"] == "Trim"

    # Resources return valid JSON
    port_json = json.loads(mcp_server.resource_portfolio())
    assert port_json["mode"] == "PAPER_TRADING"
    trades_json = json.loads(mcp_server.resource_trades())
    assert trades_json["total_matching"] == 2


def test_order_validation_and_reset_guard(isolated_ledger: Path):
    with pytest.raises(ValueError, match="Insufficient virtual cash"):
        mcp_server.place_paper_order("INFY", "BUY", 1000)

    with pytest.raises(ValueError, match="Insufficient holdings"):
        mcp_server.place_paper_order("INFY", "SELL", 1)

    with pytest.raises(ValueError, match="confirm=True"):
        mcp_server.reset_paper_account(cash=50_000.0, confirm=False)

    reset_res = mcp_server.reset_paper_account(cash=50_000.0, confirm=True)
    assert reset_res["reset"] is True
    assert reset_res["starting_cash"] == 50_000.0


def test_watchlist_management(isolated_ledger: Path):
    add_missing = mcp_server.manage_watchlist("remove", "NSE:NIFTYBEES")
    assert add_missing["changed"] is True
    assert "NSE:NIFTYBEES" not in add_missing["watchlist"]

    add_back = mcp_server.manage_watchlist("add", "niftybees")
    assert add_back["changed"] is True
    assert "NSE:NIFTYBEES" in add_back["watchlist"]

    with pytest.raises(ValueError, match="not found"):
        mcp_server.manage_watchlist("add", "NSE:DOESNOTEXIST")
