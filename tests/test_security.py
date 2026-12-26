"""Security and deployment regression tests for Milestone A."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

import pytest

import coach
import mcp_server
import server

ROOT = Path(__file__).resolve().parent.parent


def _run_asgi(app, scope, body: bytes = b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        messages.append(msg)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], dict(start.get("headers") or []), payload


def _dummy_inner(called: list[bool]):
    async def inner(scope, receive, send):
        called.append(True)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"ok":true}'})

    return inner


def test_dockerfile_includes_coach_and_non_root():
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "coach.py" in df
    assert "USER paper" in df


def test_compose_defaults_to_localhost():
    dc = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1" in dc
    assert '"8795:8795"' not in dc


def test_mcp_http_fails_closed_without_bearer_token():
    called: list[bool] = []
    app = mcp_server._McpHttpAuthWrapper(_dummy_inner(called), bearer_token="", secret_path_token="")
    status, _headers, payload = _run_asgi(
        app,
        {"type": "http", "path": "/mcp", "headers": [], "client": ("10.0.0.1", 1234)},
    )
    assert status == 401
    assert not called
    assert b"not configured" in payload


def test_mcp_http_ignores_cf_connecting_ip_unless_trusted():
    called: list[bool] = []
    app = mcp_server._McpHttpAuthWrapper(
        _dummy_inner(called),
        bearer_token="secret-tok",
        rate_limit_per_min=1,
        trust_cf_proxy=False,
    )
    base_scope = {
        "type": "http",
        "path": "/mcp",
        "client": ("10.0.0.5", 1234),
    }
    s1, _, _ = _run_asgi(
        app,
        {
            **base_scope,
            "headers": [
                (b"authorization", b"Bearer secret-tok"),
                (b"cf-connecting-ip", b"1.1.1.1"),
            ],
        },
    )
    # Different spoofed CF-Connecting-IP from same client must still hit rate limit
    s2, _, _ = _run_asgi(
        app,
        {
            **base_scope,
            "headers": [
                (b"authorization", b"Bearer secret-tok"),
                (b"cf-connecting-ip", b"2.2.2.2"),
            ],
        },
    )
    assert s1 == 200
    assert s2 == 429


def test_mcp_http_rate_limiter_is_memory_bounded():
    app = mcp_server._McpHttpAuthWrapper(
        _dummy_inner([]),
        bearer_token="secret-tok",
        max_rate_limit_entries=64,
    )
    for i in range(120):
        app._allow_ip(f"198.51.100.{i}")
    assert len(app._hits) <= 64


def _valid_backup():
    return {
        "starting_cash": 100000.0,
        "cash": 95000.0,
        "realized_pnl": 0.0,
        "total_charges": 10.0,
        "holdings": {"NSE:INFY": {"qty": 2, "avg_price": 1500.0}},
        "trades": [
            {
                "id": 1,
                "symbol": "NSE:INFY",
                "side": "BUY",
                "qty": 2,
                "price": 1500.0,
                "gross": 3000.0,
                "charges": 10.0,
                "net": -3010.0,
                "realized_pnl": 0.0,
                "timestamp": "2026-12-01T10:00:00+05:30",
            }
        ],
        "pending_orders": [],
        "watchlist": ["NSE:INFY"],
        "snapshots": [{"date": "2026-12-01", "equity": 100000.0}],
    }


def test_validate_backup_accepts_valid_ledger():
    cleaned = server._validate_backup_ledger(_valid_backup())
    assert cleaned["starting_cash"] == 100000.0
    assert cleaned["holdings"]["NSE:INFY"]["qty"] == 2
    assert len(cleaned["trades"]) == 1


@pytest.mark.parametrize(
    "mutator",
    [
        lambda b: b.update({"starting_cash": math.nan}),
        lambda b: b.update({"cash": math.inf}),
        lambda b: b.update({"total_charges": -5.0}),
        lambda b: b["holdings"]["NSE:INFY"].update({"qty": 1.5}),
        lambda b: b["trades"][0].update({"side": "SHORT"}),
        lambda b: b["trades"][0].update({"charges": -1.0}),
        lambda b: b["trades"].append(dict(b["trades"][0])),  # duplicate id
        lambda b: b["watchlist"].append("BAD SYMBOL!!!"),
        lambda b: b["snapshots"][0].update({"equity": -math.inf}),
    ],
)
def test_validate_backup_rejects_invalid_ledgers(mutator):
    data = _valid_backup()
    mutator(data)
    with pytest.raises(ValueError):
        server._validate_backup_ledger(data)


def test_coach_ssrf_guard_blocks_unsafe_urls():
    with pytest.raises(coach.CoachLLMError):
        coach._validate_llm_url("file:///etc/passwd", allow_private=True)
    with pytest.raises(coach.CoachLLMError):
        coach._validate_llm_url("http://user:pass@127.0.0.1:11434/v1", allow_private=True)
    with pytest.raises(coach.CoachLLMError):
        coach._validate_llm_url("http://169.254.169.254/latest/meta-data/", allow_private=True)
    with pytest.raises(coach.CoachLLMError):
        coach._validate_llm_url("http://127.0.0.1:11434/v1", allow_private=False)
    with pytest.raises(coach.CoachLLMError):
        coach._validate_llm_url("http://192.168.1.10:8080/v1", allow_private=False)

    assert coach._validate_llm_url("http://127.0.0.1:11434/v1", allow_private=True).startswith("http://127.0.0.1")
    assert coach._validate_llm_url("https://openrouter.ai/api/v1/chat/completions", allow_private=False).startswith("https://")
