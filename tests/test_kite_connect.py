"""Unit tests for kite_connect.py (no real network or secrets)."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from unittest import mock

import pytest

import kite_connect


def _write_env(path: Path, key: str = "testkey123", secret: str = "testsecret456") -> None:
    path.write_text(
        f"KITE_API_KEY={key}\n"
        f"KITE_API_SECRET={secret}\n"
        "KITE_REDIRECT_URL=http://localhost:8795/callback\n",
        encoding="utf-8",
    )


def test_extract_request_token_from_url_and_raw() -> None:
    assert kite_connect.extract_request_token("abc123") == "abc123"
    assert (
        kite_connect.extract_request_token(
            "http://localhost:8795/callback?status=success&request_token=tok_xyz_99&action=login"
        )
        == "tok_xyz_99"
    )
    assert kite_connect.extract_request_token("  ") == ""


def test_exchange_saves_session_with_0600_and_never_leaks_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    sess_file = tmp_path / "session.json"
    _write_env(env_file, "mykey", "mysecret")
    monkeypatch.setenv("PAPER_KITE_CONNECT_ENV_FILE", str(env_file))
    monkeypatch.setenv("PAPER_KITE_CONNECT_SESSION_FILE", str(sess_file))
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_API_SECRET", raising=False)

    captured: dict = {}

    def fake_post(path: str, data: dict) -> dict:
        captured["path"] = path
        captured["data"] = data
        return {
            "status": "success",
            "data": {
                "user_id": "AB1234",
                "user_name": "Test User",
                "login_time": "2026-12-29 16:00:00",
                "access_token": "super_secret_token",
            },
        }

    with mock.patch.object(kite_connect, "_api_post_form", side_effect=fake_post):
        res = kite_connect.exchange_request_token("http://localhost:8795/callback?request_token=req99")

    expected_checksum = hashlib.sha256(b"mykeyreq99mysecret").hexdigest()
    assert captured["path"] == "/session/token"
    assert captured["data"]["checksum"] == expected_checksum
    assert res["ok"] is True
    assert res["user_id"] == "AB1234"
    assert "access_token" not in res
    assert "api_secret" not in res

    mode = stat.S_IMODE(os.stat(sess_file).st_mode)
    assert mode == 0o600

    status = kite_connect.get_status(verify=False)
    assert status["configured"] is True
    assert status["session_present"] is True
    assert "access_token" not in status
    assert "api_secret" not in status
    assert "mysecret" not in str(status)


def test_verify_session_and_clear(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    sess_file = tmp_path / "session.json"
    _write_env(env_file)
    monkeypatch.setenv("PAPER_KITE_CONNECT_ENV_FILE", str(env_file))
    monkeypatch.setenv("PAPER_KITE_CONNECT_SESSION_FILE", str(sess_file))
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_API_SECRET", raising=False)

    kite_connect._save_session(
        {"user_id": "AB1234", "user_name": "Test User", "login_time": "2026-12-29 16:00:00", "access_token": "tok"}
    )

    def fake_get(path: str, api_key: str, access_token: str) -> dict:
        if path == "/user/profile":
            return {"data": {"user_id": "AB1234", "user_name": "Test User", "broker": "ZERODHA", "exchanges": ["NSE", "BSE"]}}
        if path == "/user/margins":
            return {"data": {"equity": {"net": 854.3}}}
        raise AssertionError(f"Unexpected path: {path}")

    with mock.patch.object(kite_connect, "_api_get", side_effect=fake_get):
        status = kite_connect.get_status(verify=True)

    assert status["verified"] is True
    assert status["broker"] == "ZERODHA"
    assert status["equity_net_margin"] == 854.3
    assert kite_connect.clear_session() is True
    assert kite_connect.clear_session() is False
    assert kite_connect.get_status(verify=False)["session_present"] is False
