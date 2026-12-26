import datetime as dt

import coach


def _make_candles(closes: list[float], volume: float = 1000.0) -> list[dict]:
    return [
        {
            "time": f"2026-12-{i + 1:02d}",
            "open": c - 0.5,
            "high": c + 1.0,
            "low": c - 1.0,
            "close": c,
            "volume": volume,
        }
        for i, c in enumerate(closes)
    ]


def test_normalize_coach_config_defaults_and_clamps():
    cfg = coach.normalize_coach_config({})
    assert cfg["enabled"] is True
    assert cfg["tone"] == "teacher"
    assert cfg["llm_provider"] == "openrouter"
    assert cfg["llm_model"] == "deepseek/deepseek-chat"
    assert cfg["max_position_pct"] == 25.0

    bad = coach.normalize_coach_config(
        {
            "tone": "invalid",
            "max_position_pct": 200,
            "fee_drag_warn_pct": 0.001,
            "rsi_overbought": 40,
            "rsi_oversold": 60,
            "llm_provider": "unknown",
        }
    )
    assert bad["tone"] == "teacher"
    assert bad["max_position_pct"] == 100.0
    assert bad["fee_drag_warn_pct"] == 0.05
    assert bad["rsi_oversold"] == 45.0
    assert bad["rsi_overbought"] == 55.0
    assert bad["llm_provider"] == "openrouter"


def test_evaluate_pre_trade_flags_concentration_fee_drag_and_rsi():
    rising = [100 + i * 2.0 for i in range(30)]
    candles = _make_candles(rising)
    res = coach.evaluate_pre_trade(
        symbol="NSE:INFY",
        side="BUY",
        order_type="MARKET",
        qty=20,
        price=1600.0,  # 32,000 order
        charges_total=160.0,  # 0.50% fee drag
        summary={"total_equity": 100000.0, "cash": 50000.0},
        holding={"current_value": 10000.0},
        candles=candles,
        market_status={"status": "CLOSED"},
        tag="",
        note="",
        config={"tone": "teacher", "max_position_pct": 25.0, "fee_drag_warn_pct": 0.25},
        now_utc=dt.datetime(2026, 12, 26, 6, 0, tzinfo=dt.timezone.utc),
    )
    codes = {c["code"] for c in res["checks"]}
    assert "market_closed" in codes
    assert "concentration" in codes
    assert "cash_deploy" in codes
    assert "fee_drag" in codes
    assert "rsi_overbought" in codes
    assert "journal_empty" in codes
    assert res["score"] < 60
    assert res["socratic_prompt"]
    # Teacher tone includes "why" explanations
    assert any(c["why"] for c in res["checks"])


def test_evaluate_pre_trade_risk_manager_tone_omits_why():
    res = coach.evaluate_pre_trade(
        symbol="NSE:NIFTYBEES",
        side="BUY",
        order_type="LIMIT",
        qty=5,
        price=250.0,
        charges_total=0.25,
        summary={"total_equity": 100000.0, "cash": 50000.0},
        holding=None,
        candles=_make_candles([248.0] * 25),
        market_status={"status": "OPEN"},
        tag="etf-core",
        note="dip buy",
        config={"tone": "risk_manager", "socratic_prompts": False},
    )
    assert res["tone"] == "risk_manager"
    assert res["socratic_prompt"] == ""
    assert all(c["why"] == "" for c in res["checks"])
    assert res["checks"][0]["code"] == "looks_balanced"


def test_evaluate_pre_trade_disabled_returns_empty():
    res = coach.evaluate_pre_trade(
        symbol="NSE:NIFTYBEES",
        side="BUY",
        order_type="MARKET",
        qty=1,
        price=250.0,
        charges_total=0.05,
        summary={"total_equity": 100000.0, "cash": 50000.0},
        holding=None,
        candles=[],
        market_status={"status": "CLOSED"},
        config={"enabled": False},
    )
    assert res["enabled"] is False
    assert res["checks"] == []


def test_explain_chart_detects_uptrend_and_levels():
    closes = [100 + i * 1.2 for i in range(55)]
    candles = _make_candles(closes, volume=1000.0)
    candles[-1]["volume"] = 2000.0
    out = coach.explain_chart(
        symbol="NSE:NIFTYBEES",
        interval="day",
        candles=candles,
        quote={"ltp": closes[-1]},
        config={"tone": "teacher"},
    )
    assert out["trend"] == "Uptrend"
    assert out["metrics"]["sma20"] is not None
    assert out["metrics"]["sma50"] is not None
    assert out["metrics"]["rsi"] is not None
    assert out["metrics"]["vol_ratio"] == 2.0
    assert any(b["code"] == "range" for b in out["bullets"])


def test_build_portfolio_debrief_scores_and_flags():
    debrief = coach.build_portfolio_debrief(
        summary={
            "total_equity": 100000.0,
            "cash": 40000.0,
            "invested": 60000.0,
            "total_charges": 30.0,
            "overall_pnl_pct": 2.5,
        },
        holdings=[
            {"symbol": "NSE:NIFTYBEES", "current_value": 35000.0},
            {"symbol": "NSE:INFY", "current_value": 25000.0},
        ],
        trades=[
            {"side": "BUY", "tag": "etf-core", "note": "starter"},
            {"side": "SELL", "tag": "", "note": "", "realized_pnl": 120.0},
        ],
        config={"tone": "teacher", "max_position_pct": 25.0},
    )
    watch_codes = {w["code"] for w in debrief["watchouts"]}
    hi_codes = {h["code"] for h in debrief["highlights"]}
    assert "top_concentration" in watch_codes
    assert "journal_gap" in watch_codes
    assert "cash_balance" in hi_codes
    assert "low_fee_drag" in hi_codes
    assert debrief["metrics"]["win_rate_pct"] == 100.0


def test_build_chat_context_and_system_prompt():
    ctx = coach.build_chat_context(
        summary={"starting_cash": 100000, "total_equity": 102000, "cash": 40000, "invested": 60000},
        holdings=[{"symbol": "NSE:NIFTYBEES", "qty": 10, "avg_price": 250, "ltp": 255, "current_value": 2550}],
        trades=[{"id": 1, "timestamp": "2026-12-26T10:00:00+05:30", "side": "BUY", "symbol": "NSE:NIFTYBEES", "qty": 10, "price": 250, "charges": 0.5, "tag": "etf-core", "note": "starter"}],
        active_symbol="NSE:NIFTYBEES",
        active_interval="day",
        active_quote={"ltp": 255.0, "change_pct": 0.8},
        chart_explain={"trend": "Uptrend", "metrics": {"rsi": 58.2}},
        config={"tone": "teacher"},
    )
    assert ctx["mode"] == "PAPER_TRADING"
    assert ctx["active_chart"]["symbol"] == "NSE:NIFTYBEES"
    assert ctx["holdings"][0]["qty"] == 10
    assert ctx["recent_trades"][0]["realized_pnl"] is None

    teacher_prompt = coach.build_system_prompt({"tone": "teacher"}, ctx)
    rm_prompt = coach.build_system_prompt({"tone": "risk_manager"}, ctx)
    assert "Explain WHY" in teacher_prompt
    assert "risk manager" in rm_prompt.lower()
    assert "NSE:NIFTYBEES" in teacher_prompt


def test_call_llm_chat_requires_key_for_openrouter():
    try:
        coach.call_llm_chat(
            messages=[{"role": "user", "content": "Review my portfolio"}],
            config={"llm_provider": "openrouter", "llm_model": "deepseek/deepseek-chat"},
            api_key="",
        )
        raise AssertionError("Expected CoachLLMError")
    except coach.CoachLLMError as exc:
        assert "openrouter" in str(exc).lower()


def test_call_llm_chat_openrouter_success(monkeypatch):
    captured = {}

    class FakeResp:
        status_code = 200
        content = b"{}"
        text = ""

        def json(self):
            return {
                "model": "deepseek/deepseek-chat",
                "choices": [{"message": {"content": "Your cash buffer looks healthy."}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 18},
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResp()

    monkeypatch.setattr(coach.requests, "post", fake_post)
    out = coach.call_llm_chat(
        messages=[{"role": "user", "content": "How is my cash?"}],
        config={"llm_provider": "openrouter", "llm_model": "deepseek/deepseek-chat", "tone": "teacher"},
        context={"mode": "PAPER_TRADING"},
        api_key="test-key-placeholder",
    )
    assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-key-placeholder"
    assert captured["json"]["model"] == "deepseek/deepseek-chat"
    assert out["reply"] == "Your cash buffer looks healthy."
    assert out["usage"]["completion_tokens"] == 18


def test_stream_llm_chat_openrouter_events(monkeypatch):
    class FakeStreamResp:
        status_code = 200
        text = ""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self, decode_unicode=False):
            yield 'data: {"model":"deepseek/deepseek-chat","choices":[{"delta":{"content":"Price ₹288.53 — "}}]}'.encode("utf-8")
            yield 'data: {"model":"deepseek/deepseek-chat","choices":[{"delta":{"content":"looks steady"}}]}'.encode("utf-8")
            yield b"data: [DONE]"

    monkeypatch.setattr(coach.requests, "post", lambda *a, **kw: FakeStreamResp())
    events = list(
        coach.stream_llm_chat(
            messages=[{"role": "user", "content": "Hi"}],
            config={"llm_provider": "openrouter", "llm_model": "deepseek/deepseek-chat"},
            api_key="test-key-placeholder",
        )
    )
    assert events[0]["type"] == "meta"
    deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert deltas == "Price ₹288.53 — looks steady"
    assert events[-1]["type"] == "done"


def test_normalize_chat_url_and_discover_local(monkeypatch):
    assert coach._normalize_chat_url("local", "http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1/chat/completions"
    assert coach._normalize_chat_url("local", "http://127.0.0.1:1234") == "http://127.0.0.1:1234/v1/chat/completions"
    assert coach._normalize_chat_url("openrouter", "") == "https://openrouter.ai/api/v1/chat/completions"
    assert coach._models_url_from_base("http://127.0.0.1:11434/v1/chat/completions") == "http://127.0.0.1:11434/v1/models"

    class FakeGetResp:
        status_code = 200
        content = b"{}"

        def json(self):
            return {"data": [{"id": "qwen2.5:7b"}, {"id": "deepseek-r1:8b"}]}

    def fake_get(url, timeout=None):
        if "11434" in url:
            return FakeGetResp()
        raise coach.requests.ConnectionError("offline")

    monkeypatch.setattr(coach.requests, "get", fake_get)
    servers = coach.discover_local_models()
    ollama = next(s for s in servers if s["name"] == "Ollama")
    lm = next(s for s in servers if s["name"] == "LM Studio")
    assert ollama["reachable"] is True
    assert ollama["models"] == ["qwen2.5:7b", "deepseek-r1:8b"]
    assert lm["reachable"] is False
