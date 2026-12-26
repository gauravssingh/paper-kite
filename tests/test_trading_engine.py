"""Unit and concurrency tests for Milestone B trading engine correctness."""

from __future__ import annotations

import math
import threading
from pathlib import Path

import pytest

import paper
import server


def _assert_accounting_invariant(ledger: dict) -> None:
    cash = float(ledger["cash"])
    starting = float(ledger["starting_cash"])
    realized = float(ledger["realized_pnl"])
    holdings_basis = sum(
        float(p.get("cost_basis", p["qty"] * p["avg_price"]))
        for p in ledger.get("holdings", {}).values()
    )
    assert cash + holdings_basis == pytest.approx(starting + realized, abs=0.02)


@pytest.mark.parametrize("bad_qty", [0, -1, 1.5, True, False, "2.5", "abc", None])
def test_validate_qty_rejects_invalid(bad_qty):
    with pytest.raises(ValueError):
        paper.validate_qty(bad_qty)


@pytest.mark.parametrize("bad_price", [0, -10, math.nan, math.inf, -math.inf, True, "bad", None])
def test_validate_price_rejects_invalid(bad_price):
    with pytest.raises(ValueError):
        paper.validate_price(bad_price)


@pytest.mark.parametrize("bad_charges", [-0.01, math.nan, math.inf, True, None])
def test_validate_charges_rejects_invalid(bad_charges):
    with pytest.raises(ValueError):
        paper.validate_charges(bad_charges)


def test_fee_inclusive_accounting_full_lifecycle():
    ledger = paper.default_ledger(100_000.0)
    ledger["trades"] = [
        # 1. Buy 10 @ 100, charges 5 -> cost 1005, avg 100.50
        {
            "id": 1,
            "timestamp": "2026-11-01T10:00:00+05:30",
            "symbol": "NSE:INFY",
            "side": "BUY",
            "qty": 10,
            "price": 100.0,
            "gross": 1000.0,
            "charges": 5.0,
        },
        # 2. Buy 10 @ 200, charges 10 -> cost 2010, total basis 3015, avg 150.75
        {
            "id": 2,
            "timestamp": "2026-11-02T10:00:00+05:30",
            "symbol": "NSE:INFY",
            "side": "BUY",
            "qty": 10,
            "price": 200.0,
            "gross": 2000.0,
            "charges": 10.0,
        },
        # 3. Partial sell 5 @ 220, charges 4 -> proceeds 1096, sold basis 753.75 -> realized 342.25
        {
            "id": 3,
            "timestamp": "2026-11-03T10:00:00+05:30",
            "symbol": "NSE:INFY",
            "side": "SELL",
            "qty": 5,
            "price": 220.0,
            "gross": 1100.0,
            "charges": 4.0,
        },
        # 4. Complete sell 15 @ 140 (loss), charges 6 -> proceeds 2094, sold basis 2261.25 -> realized -167.25
        {
            "id": 4,
            "timestamp": "2026-11-04T10:00:00+05:30",
            "symbol": "NSE:INFY",
            "side": "SELL",
            "qty": 15,
            "price": 140.0,
            "gross": 2100.0,
            "charges": 6.0,
        },
    ]
    out = paper.recompute_ledger(ledger)
    assert out["holdings"] == {}
    assert out["trades"][2]["realized_pnl"] == pytest.approx(342.25, abs=0.01)
    assert out["trades"][3]["realized_pnl"] == pytest.approx(-167.25, abs=0.01)
    assert out["realized_pnl"] == pytest.approx(175.00, abs=0.01)
    assert out["total_charges"] == pytest.approx(25.00, abs=0.01)
    _assert_accounting_invariant(out)


def test_concurrent_pending_order_fills_only_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ledger_file = tmp_path / "paper_ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", ledger_file)
    ledger = paper.default_ledger(100_000.0)
    ledger["pending_orders"] = [
        {
            "id": 1,
            "symbol": "NSE:INFY",
            "side": "BUY",
            "order_type": "LIMIT",
            "qty": 5,
            "price": 1500.0,
            "status": "OPEN",
        }
    ]
    paper.save_ledger(ledger)
    monkeypatch.setattr(
        server.PROVIDER,
        "fetch_charges",
        lambda sym, side, qty, price: {"total": 1.0, "transaction_tax": 0.0},
    )

    quotes = {"NSE:INFY": {"last_price": 1490.0}}
    results: list[list[dict]] = []
    res_lock = threading.Lock()
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        filled = server.process_pending_orders(quotes)
        with res_lock:
            results.append(filled)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total_filled = sum(len(r) for r in results)
    assert total_filled == 1
    final_ledger = paper.load_ledger()
    assert len(final_ledger["trades"]) == 1
    assert final_ledger.get("pending_orders", []) == []
    _assert_accounting_invariant(final_ledger)
