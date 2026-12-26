"""Tests for self-hosted config, pluggable providers, password auth, and backup/restore."""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import auth
import config
import doctor
import paper
import providers
import server
import setup_wizard


def test_validate_symbol_accepts_valid():
    assert config.validate_symbol("infy") == "NSE:INFY"
    assert config.validate_symbol("NSE:NIFTYBEES") == "NSE:NIFTYBEES"
    assert config.validate_symbol("BSE:TCS") == "BSE:TCS"
    assert config.validate_symbol("M&M") == "NSE:M&M"


@pytest.mark.parametrize("bad", ["", "NSE:INFY;rm -rf /", "NASD:AAPL", "NSE:../etc", "INFY$(id)"])
def test_validate_symbol_rejects_invalid(bad):
    with pytest.raises(ValueError):
        config.validate_symbol(bad)


def test_env_loader_and_auth_mode(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("PAPER_DATA_PROVIDER=demo\nPAPER_PASSWORD=secret123\n", encoding="utf-8")
    monkeypatch.delenv("PAPER_DATA_PROVIDER", raising=False)
    monkeypatch.delenv("PAPER_AUTH_MODE", raising=False)
    monkeypatch.delenv("PAPER_PASSWORD", raising=False)
    monkeypatch.delenv("PAPER_KITE_OIDC_ENABLED", raising=False)

    assert config.parse_env_file(env_file) is True
    assert config.resolve_data_provider() == "demo"
    assert config.resolve_auth_mode() == "password"


def test_demo_provider_quotes_candles_and_charges():
    prov = providers.DemoProvider()
    quotes = prov.fetch_quotes(["NSE:NIFTYBEES", "NSE:INFY"])
    assert set(quotes.keys()) == {"NSE:NIFTYBEES", "NSE:INFY"}
    assert quotes["NSE:NIFTYBEES"]["last_price"] > 0

    candles = prov.fetch_candles("NSE:NIFTYBEES", "day")
    assert len(candles) >= 50
    assert {"time", "open", "high", "low", "close", "volume"} <= set(candles[0].keys())

    etf_buy = prov.fetch_charges("NSE:NIFTYBEES", "BUY", 10, 260.0)
    stock_buy = prov.fetch_charges("NSE:INFY", "BUY", 1, 2600.0)
    assert etf_buy["transaction_tax"] == 0.0
    assert stock_buy["transaction_tax"] == 2.6
    assert etf_buy["total"] < stock_buy["total"]


def test_password_auth_roundtrip():
    svc = auth.PasswordAuthService("hunter2", secret="test-secret")
    assert svc.verify_password("hunter2") is True
    assert svc.verify_password("wrong") is False
    token, ttl = svc.create_session_cookie("BetaUser")
    assert ttl > 0
    payload = svc.verify_session_cookie(token)
    assert payload is not None
    assert payload["name"] == "BetaUser"
    assert svc.verify_session_cookie(token + "tampered") is None


def test_http_demo_mode_backup_restore_and_logout(tmp_path, monkeypatch):
    ledger_path = tmp_path / "ledger.json"
    monkeypatch.setattr(paper, "LEDGER_PATH", ledger_path)
    monkeypatch.setattr(server, "PROVIDER", providers.DemoProvider())
    monkeypatch.setattr(server, "AUTH_MODE", "none")
    monkeypatch.setattr(server, "PASSWORD_SERVICE", None)
    monkeypatch.setattr(server, "ALLOWED_HOSTS", set())

    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        health = json.loads(urllib.request.urlopen(f"{base}/healthz").read())
        assert health["ok"] is True
        assert health["provider"] == "demo"
        assert health["auth_mode"] == "none"

        state = json.loads(urllib.request.urlopen(f"{base}/api/state").read())
        assert state["provider"]["name"] == "demo"
        assert len(state["watchlist"]) > 0

        # Place a demo paper BUY
        req = urllib.request.Request(
            f"{base}/api/order",
            data=json.dumps({"symbol": "NSE:NIFTYBEES", "side": "BUY", "qty": 2, "note": "beta test"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res = json.loads(urllib.request.urlopen(req).read())
        assert res["trade"]["qty"] == 2

        # Export backup
        backup = json.loads(urllib.request.urlopen(f"{base}/api/backup").read())
        assert len(backup["trades"]) == 1

        # Reset account
        reset_req = urllib.request.Request(
            f"{base}/api/reset",
            data=json.dumps({"cash": 50000}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(reset_req).read()
        after_reset = json.loads(urllib.request.urlopen(f"{base}/api/state").read())
        assert after_reset["trades"] == []

        # Restore backup
        restore_req = urllib.request.Request(
            f"{base}/api/backup/restore",
            data=json.dumps(backup).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        restored = json.loads(urllib.request.urlopen(restore_req).read())
        assert restored["ok"] is True
        assert restored["trades"] == 1

        # Logout never 404s in none mode
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedirect)
        with pytest.raises(urllib.error.HTTPError) as exc:
            opener.open(f"{base}/auth/logout")
        assert exc.value.code == 302
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_doctor_diagnostics_flags_missing_password_and_kite(monkeypatch):
    monkeypatch.setenv("PAPER_AUTH_MODE", "password")
    monkeypatch.setenv("PAPER_PASSWORD", "")
    auth_check = doctor.check_auth("127.0.0.1")
    assert auth_check["status"] == doctor.STATUS_FAIL
    assert "PAPER_PASSWORD" in auth_check["fix"]

    monkeypatch.setenv("PAPER_AUTH_MODE", "none")
    warn_check = doctor.check_auth("0.0.0.0")
    assert warn_check["status"] == doctor.STATUS_WARN

    monkeypatch.setenv("PAPER_DATA_PROVIDER", "kite")
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)
    kite_check = doctor.check_provider(network_probe=False)
    assert kite_check["status"] == doctor.STATUS_FAIL
    assert "yahoo" in kite_check["fix"]

    monkeypatch.setenv("PAPER_DATA_PROVIDER", "demo")
    demo_check = doctor.check_provider(network_probe=False)
    assert demo_check["status"] == doctor.STATUS_OK


def test_setup_wizard_writes_env_and_preserves_existing_ledger(tmp_path):
    env_file = tmp_path / ".env"
    setup_wizard.write_env_config(
        host="0.0.0.0",
        port=8810,
        data_dir="./data",
        provider="demo",
        auth_mode="password",
        password="strong-beta-password",
        session_secret="abc123",
        target_path=env_file,
    )
    text = env_file.read_text(encoding="utf-8")
    assert "PAPER_PORT=8810" in text
    assert "PAPER_DATA_PROVIDER=demo" in text
    assert "PAPER_AUTH_MODE=password" in text
    assert "PAPER_PASSWORD=strong-beta-password" in text
    assert (env_file.stat().st_mode & 0o777) == 0o600

    ledger_file = tmp_path / "data" / "paper_ledger.json"
    assert setup_wizard.init_ledger_if_missing(500_000.0, ledger_file) is True
    assert json.loads(ledger_file.read_text(encoding="utf-8"))["starting_cash"] == 500_000.0
    # Second call must NOT overwrite existing ledger
    assert setup_wizard.init_ledger_if_missing(100_000.0, ledger_file) is False
    assert json.loads(ledger_file.read_text(encoding="utf-8"))["starting_cash"] == 500_000.0


def test_http_doctor_and_setup_complete(tmp_path, monkeypatch):
    ledger_path = tmp_path / "ledger.json"
    env_path = tmp_path / ".env"
    monkeypatch.setattr(paper, "LEDGER_PATH", ledger_path)
    monkeypatch.setattr(setup_wizard, "ENV_PATH", env_path)
    monkeypatch.setattr(server, "PROVIDER", providers.DemoProvider())
    monkeypatch.setattr(server, "AUTH_MODE", "none")
    monkeypatch.setattr(server, "PASSWORD_SERVICE", None)
    monkeypatch.setattr(server, "ALLOWED_HOSTS", set())

    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        doc = json.loads(urllib.request.urlopen(f"{base}/api/doctor").read())
        assert "checks" in doc and len(doc["checks"]) >= 5

        req = urllib.request.Request(
            f"{base}/api/setup/complete",
            data=json.dumps({
                "name": "Rohan",
                "experience": "intermediate",
                "starting_cash": 250000,
                "watchlist": ["NSE:NIFTYBEES", "NSE:INFY", "BAD;SYM"],
                "enable_password": False,
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res = json.loads(urllib.request.urlopen(req).read())
        assert res["ok"] is True
        assert res["profile"]["name"] == "Rohan"
        assert res["profile"]["experience"] == "intermediate"
        assert res["watchlist_count"] == 2

        st = json.loads(urllib.request.urlopen(f"{base}/api/state").read())
        assert st["summary"]["starting_cash"] == 250000.0
        assert st["profile"]["onboarded"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
