"""Tests for atomic ledger writes, Kite auth error detection, and PWA assets."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import paper
import server


def test_save_ledger_atomic_and_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "paper_ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", target)

    data = paper.default_ledger(125_000.0)
    paper.save_ledger(data)

    assert target.is_file()
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert loaded["starting_cash"] == 125_000.0
    # No leftover temp files in directory
    assert [p.name for p in tmp_path.iterdir()] == ["paper_ledger.json"]


def test_save_ledger_cleans_up_temp_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "paper_ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", target)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(paper.json, "dump", boom)

    with pytest.raises(OSError, match="disk full"):
        paper.save_ledger({"cash": 100})

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "msg,expected",
    [
        ("Incorrect `api_key` or `access_token`.", True),
        ("TokenException: Token is invalid or has expired.", True),
        ("HTTP 401 Unauthorized — run kite auth login", True),
        ("Session expired, please login again", True),
        ("network timeout connecting to server", False),
        ("invalid symbol NSE:FOOBAR", False),
    ],
)
def test_is_kite_auth_error(msg: str, expected: bool) -> None:
    assert paper.is_kite_auth_error(msg) is expected


def test_run_kite_json_raises_typed_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            returncode=1,
            stdout="",
            stderr="Incorrect `api_key` or `access_token`.",
        )

    monkeypatch.setattr(paper.subprocess, "run", fake_run)
    with pytest.raises(paper.KiteAuthError):
        paper.run_kite_json(["market", "quote", "NSE:INFY"])


def test_pwa_assets_exist_and_public() -> None:
    web = Path(server.WEB_DIR)
    manifest_path = web / "manifest.webmanifest"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert "/manifest.webmanifest" in server.PUBLIC_STATIC_PATHS
    for icon in manifest["icons"]:
        rel = icon["src"].lstrip("/")
        assert (web / rel).is_file()
        assert icon["src"] in server.PUBLIC_STATIC_PATHS
    assert (web / "icons" / "apple-touch-icon.png").is_file()
    assert "/icons/apple-touch-icon.png" in server.PUBLIC_STATIC_PATHS


def test_build_state_payload_degrades_on_kite_auth_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "paper_ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", target)
    ledger = paper.default_ledger(50_000.0)
    ledger["watchlist"] = ["NSE:NIFTYBEES"]
    paper.save_ledger(ledger)

    def fail_quotes(symbols):
        raise paper.KiteAuthError("Session expired — run kite auth login")

    monkeypatch.setattr(server, "get_quotes_cached", fail_quotes)
    monkeypatch.setattr(server, "_kite_status", dict(server._kite_status))
    server._set_kite_status(False, auth_expired=True, message="Session expired")

    payload = server.build_state_payload()
    assert payload["summary"]["cash"] == 50_000.0
    assert payload["kite_status"]["ok"] is False
    assert payload["kite_status"]["auth_expired"] is True
    assert payload["kite_status"]["reauth_cmd"] == "kite auth login"
