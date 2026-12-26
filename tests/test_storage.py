"""Tests for Milestone C SQLite storage, migration, and snapshot unification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import storage


def _sample_ledger() -> dict:
    return {
        "created_at": "2026-10-01T09:15:00+05:30",
        "starting_cash": 100000.0,
        "cash": 95000.0,
        "realized_pnl": 150.25,
        "total_charges": 20.5,
        "holdings": {
            "NSE:INFY": {"qty": 2, "avg_price": 1505.0, "cost_basis": 3010.0}
        },
        "trades": [
            {
                "id": 1,
                "timestamp": "2026-10-01T15:30:00+05:30",
                "symbol": "NSE:INFY",
                "side": "BUY",
                "qty": 2,
                "price": 1500.0,
                "gross": 3000.0,
                "charges": 10.0,
                "net": -3010.0,
                "realized_pnl": 0.0,
                "tag": "swing",
                "note": "Initial entry",
                "backdated": True,
            }
        ],
        "pending_orders": [
            {
                "id": 1,
                "created_at": "2026-10-02T10:00:00+05:30",
                "symbol": "NSE:NIFTYBEES",
                "side": "BUY",
                "order_type": "LIMIT",
                "qty": 5,
                "price": 240.0,
                "status": "OPEN",
            }
        ],
        "watchlist": ["NSE:INFY", "NSE:NIFTYBEES"],
        "snapshots": [{"date": "2026-10-01", "equity": 100000.0}],
        "equity_snapshots": [{"date": "2026-10-02", "equity": 100150.25}],
        "profile": {"name": "Trader"},
    }


def test_sqlite_roundtrip_and_snapshot_unification(tmp_path: Path):
    db_path = tmp_path / "paper_kite.db"
    store = storage.LedgerStore(db_path)
    src = _sample_ledger()
    store.save_ledger(src)

    loaded = store.load_ledger()
    assert loaded["starting_cash"] == 100000.0
    assert loaded["cash"] == 95000.0
    assert loaded["realized_pnl"] == 150.25
    assert loaded["holdings"]["NSE:INFY"]["cost_basis"] == 3010.0
    assert loaded["trades"][0]["backdated"] is True
    assert loaded["pending_orders"][0]["status"] == "OPEN"
    assert loaded["watchlist"] == ["NSE:INFY", "NSE:NIFTYBEES"]
    # Both legacy equity_snapshots and snapshots unified into `snapshots`
    assert [s["date"] for s in loaded["snapshots"]] == ["2026-10-01", "2026-10-02"]
    assert loaded["profile"] == {"name": "Trader"}


def test_migrate_from_json_backs_up_and_refuses_overwrite(tmp_path: Path):
    json_path = tmp_path / "paper_ledger.json"
    db_path = tmp_path / "paper_kite.db"
    json_path.write_text(json.dumps(_sample_ledger()), encoding="utf-8")

    store = storage.LedgerStore(db_path)
    report = store.migrate_from_json(json_path, backup=True)

    assert report["trades"] == 1
    assert report["holdings"] == 1
    assert report["snapshots"] == 2
    assert report["backup_path"] is not None
    assert Path(report["backup_path"]).exists()
    # Original JSON preserved untouched
    assert json_path.exists()

    # Refuses to overwrite existing non-empty SQLite DB
    with pytest.raises(FileExistsError):
        store.migrate_from_json(json_path)


def test_paper_sqlite_backend_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import paper

    json_path = tmp_path / "paper_ledger.json"
    json_path.write_text(json.dumps(_sample_ledger()), encoding="utf-8")
    monkeypatch.setattr(paper, "LEDGER_PATH", json_path)
    monkeypatch.setenv("PAPER_STORAGE_BACKEND", "sqlite")

    loaded = paper.load_ledger()
    assert loaded["cash"] == 95000.0
    assert json_path.with_suffix(".db").exists()

    loaded["cash"] = 94000.0
    paper.save_ledger(loaded)
    reloaded = paper.load_ledger()
    assert reloaded["cash"] == 94000.0
    # Original JSON untouched
    assert json.loads(json_path.read_text(encoding="utf-8"))["cash"] == 95000.0
