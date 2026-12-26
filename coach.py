"""Rule-based Trading Coach & Teacher for paper-kite.

Zero-cost, deterministic analysis grounded in real Kite quotes, OHLCV candles,
charge estimates, and the local paper-trading ledger. Designed so Phase 2
(OpenRouter / DeepSeek conversational co-pilot) can reuse the exact same
structured context.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
from typing import Any
from urllib.parse import urlparse

import requests

DEFAULT_COACH_CONFIG: dict[str, Any] = {
    "enabled": True,
    "tone": "teacher",  # "teacher" | "risk_manager"
    "socratic_prompts": True,
    "max_position_pct": 25.0,
    "fee_drag_warn_pct": 0.25,
    "cash_deploy_warn_pct": 50.0,
    "rsi_overbought": 70.0,
    "rsi_oversold": 30.0,
    # Stored now for Phase 2 conversational co-pilot
    "llm_provider": "openrouter",
    "llm_model": "deepseek/deepseek-chat",
}

VALID_TONES = ("teacher", "risk_manager")
VALID_PROVIDERS = ("openrouter", "openai", "anthropic", "local")


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return round(max(lo, min(hi, num)), 2)


def normalize_coach_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    tone = str(src.get("tone", DEFAULT_COACH_CONFIG["tone"])).strip().lower()
    if tone not in VALID_TONES:
        tone = "teacher"
    provider = str(src.get("llm_provider", DEFAULT_COACH_CONFIG["llm_provider"])).strip().lower()
    if provider not in VALID_PROVIDERS:
        provider = "openrouter"
    model = str(src.get("llm_model", DEFAULT_COACH_CONFIG["llm_model"]) or "").strip()
    if not model:
        model = DEFAULT_COACH_CONFIG["llm_model"]
    rsi_ob = _clamp_float(src.get("rsi_overbought"), DEFAULT_COACH_CONFIG["rsi_overbought"], 55.0, 90.0)
    rsi_os = _clamp_float(src.get("rsi_oversold"), DEFAULT_COACH_CONFIG["rsi_oversold"], 10.0, 45.0)
    if rsi_os >= rsi_ob:
        rsi_os = 30.0
        rsi_ob = 70.0

    return {
        "enabled": bool(src.get("enabled", DEFAULT_COACH_CONFIG["enabled"])),
        "tone": tone,
        "socratic_prompts": bool(src.get("socratic_prompts", DEFAULT_COACH_CONFIG["socratic_prompts"])),
        "max_position_pct": _clamp_float(
            src.get("max_position_pct"), DEFAULT_COACH_CONFIG["max_position_pct"], 5.0, 100.0
        ),
        "fee_drag_warn_pct": _clamp_float(
            src.get("fee_drag_warn_pct"), DEFAULT_COACH_CONFIG["fee_drag_warn_pct"], 0.05, 5.0
        ),
        "cash_deploy_warn_pct": _clamp_float(
            src.get("cash_deploy_warn_pct"), DEFAULT_COACH_CONFIG["cash_deploy_warn_pct"], 10.0, 100.0
        ),
        "rsi_overbought": rsi_ob,
        "rsi_oversold": rsi_os,
        "llm_provider": provider,
        "llm_model": model[:100],
    }


def _sma(closes: list[float], period: int) -> float | None:
    if len(closes) < period or period <= 0:
        return None
    return round(sum(closes[-period:]) / period, 2)


def _ema(closes: list[float], period: int) -> float | None:
    if len(closes) < period or period <= 0:
        return None
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    for c in closes[period:]:
        ema = c * k + ema * (1.0 - k)
    return round(ema, 2)


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period or period <= 0:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        if d >= 0:
            gains += d
        else:
            losses -= d
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(0.0, d)) / period
        avg_loss = (avg_loss * (period - 1) + max(0.0, -d)) / period
    if avg_gain == 0 and avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def _is_etf_like(symbol: str) -> bool:
    ts = symbol.split(":")[-1].upper()
    return "BEES" in ts or "ETF" in ts or ts in {"SILVER", "GOLDCASE", "NIFTYIETF", "JUNIORBEES"}


def _is_early_open_ist(now_utc: dt.datetime | None = None) -> bool:
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    ist = now.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    if ist.weekday() >= 5:
        return False
    mins = ist.hour * 60 + ist.minute
    return (9 * 60 + 15) <= mins < (9 * 60 + 20)


def _score_from_checks(checks: list[dict[str, Any]]) -> int:
    penalty = 0
    for c in checks:
        sev = c.get("severity")
        if sev == "risk":
            penalty += 22
        elif sev == "warn":
            penalty += 10
        elif sev == "info":
            penalty += 2
    return max(0, min(100, 100 - penalty))


def _grade_from_score(score: int) -> str:
    if score >= 92:
        return "A"
    if score >= 84:
        return "B+"
    if score >= 75:
        return "B"
    if score >= 65:
        return "C+"
    if score >= 50:
        return "C"
    return "D"


def _fmt_check(
    *,
    severity: str,
    code: str,
    title: str,
    detail: str,
    why: str,
    tone: str,
) -> dict[str, Any]:
    return {
        "severity": severity,  # "ok" | "info" | "warn" | "risk"
        "code": code,
        "title": title,
        "detail": detail,
        "why": why if tone == "teacher" else "",
    }


def evaluate_pre_trade(
    *,
    symbol: str,
    side: str,
    order_type: str,
    qty: int,
    price: float,
    charges_total: float,
    summary: dict[str, Any],
    holding: dict[str, Any] | None,
    candles: list[dict[str, Any]] | None,
    market_status: dict[str, Any] | None,
    tag: str = "",
    note: str = "",
    config: dict[str, Any] | None = None,
    now_utc: dt.datetime | None = None,
) -> dict[str, Any]:
    cfg = normalize_coach_config(config)
    tone = cfg["tone"]
    side_u = side.upper()
    otype_u = order_type.upper()
    gross = max(0.0, qty * price)
    checks: list[dict[str, Any]] = []

    if not cfg["enabled"]:
        return {
            "enabled": False,
            "tone": tone,
            "score": 100,
            "checks": [],
            "socratic_prompt": "",
        }

    # 1. Market timing & order type
    ms_state = str((market_status or {}).get("status", "CLOSED")).upper()
    if ms_state != "OPEN" and otype_u == "MARKET":
        checks.append(
            _fmt_check(
                severity="info",
                code="market_closed",
                title=f"Market is {ms_state}",
                detail="This paper MARKET order fills immediately at the last known LTP.",
                why="In live trading, market orders placed outside 9:15–15:30 IST can gap sharply at the next open. Practicing with LIMIT orders helps you control your exact entry price.",
                tone=tone,
            )
        )
    elif _is_early_open_ist(now_utc) and otype_u == "MARKET":
        checks.append(
            _fmt_check(
                severity="warn",
                code="early_open_volatility",
                title="Opening 5 minutes",
                detail="Spreads are wide right after 09:15 IST — consider a LIMIT order.",
                why="Overnight news and queued orders create extra volatility from 09:15 to 09:20 IST, so market orders often get worse fills than expected.",
                tone=tone,
            )
        )

    # 2. Concentration & cash deployment (BUY)
    equity = float(summary.get("total_equity") or 0.0)
    cash = float(summary.get("cash") or 0.0)
    if side_u == "BUY" and equity > 0:
        cur_val = float((holding or {}).get("current_value") or 0.0)
        new_val = cur_val + gross
        new_weight = (new_val / equity) * 100.0
        max_wt = float(cfg["max_position_pct"])
        if new_weight > max_wt:
            checks.append(
                _fmt_check(
                    severity="risk" if new_weight > max_wt + 10 else "warn",
                    code="concentration",
                    title=f"Position weight {new_weight:.1f}%",
                    detail=f"Exceeds your {max_wt:.0f}% single-symbol limit after this BUY.",
                    why="If one stock takes too much of your portfolio, a single bad earnings report can wipe out gains from several winners. Spreading risk keeps drawdowns manageable.",
                    tone=tone,
                )
            )
        if cash > 0:
            deploy_pct = (gross / cash) * 100.0
            if deploy_pct > float(cfg["cash_deploy_warn_pct"]):
                checks.append(
                    _fmt_check(
                        severity="warn",
                        code="cash_deploy",
                        title=f"Uses {deploy_pct:.0f}% of free cash",
                        detail=f"Leaves ₹{max(0.0, cash - gross):,.0f} cash for dips or other ideas.",
                        why="Deploying most of your remaining cash in one trade reduces flexibility if a better setup appears or if you want to average in gradually.",
                        tone=tone,
                    )
                )

    # 3. SELL checks (owned qty & fee-adjusted P&L)
    if side_u == "SELL":
        owned_qty = int((holding or {}).get("qty") or 0)
        if qty > owned_qty:
            checks.append(
                _fmt_check(
                    severity="risk",
                    code="insufficient_qty",
                    title="Not enough shares owned",
                    detail=f"You own {owned_qty}, trying to sell {qty}.",
                    why="In CNC delivery mode you can only sell shares you already hold (no short-selling).",
                    tone=tone,
                )
            )
        elif holding:
            avg_px = float(holding.get("avg_price") or 0.0)
            est_net = gross - (avg_px * qty) - charges_total
            if avg_px > 0 and gross > avg_px * qty and est_net < 0:
                checks.append(
                    _fmt_check(
                        severity="warn",
                        code="charges_flip_profit",
                        title="Charges wipe out gross gain",
                        detail=f"Net realized P&L turns {est_net:,.2f} after ₹{charges_total:.2f} fees.",
                        why="Even when your sell price is slightly above your buy price, STT and statutory fees can turn a small green trade into a net loss.",
                        tone=tone,
                    )
                )

    # 4. Fee drag check
    if gross > 0 and charges_total >= 0:
        fee_pct = (charges_total / gross) * 100.0
        warn_fee = float(cfg["fee_drag_warn_pct"])
        if fee_pct >= warn_fee:
            etf_hint = (
                "Even small lots face minimum statutory/DP fees."
                if _is_etf_like(symbol)
                else "Individual stocks carry higher delivery STT (~0.1%) than equity ETFs."
            )
            checks.append(
                _fmt_check(
                    severity="warn" if fee_pct < warn_fee * 2 else "risk",
                    code="fee_drag",
                    title=f"High fee drag ({fee_pct:.2f}%)",
                    detail=f"₹{charges_total:.2f} charges on a ₹{gross:,.0f} order.",
                    why=f"Your trade has to move +{fee_pct:.2f}% just to break even on costs. {etf_hint}",
                    tone=tone,
                )
            )

    # 5. Momentum / stretch check from candles
    closes = [float(c["close"]) for c in (candles or []) if c.get("close") is not None]
    if len(closes) >= 20:
        rsi = _rsi(closes, 14)
        sma20 = _sma(closes, 20)
        if rsi is not None:
            if side_u == "BUY" and rsi >= float(cfg["rsi_overbought"]):
                checks.append(
                    _fmt_check(
                        severity="warn",
                        code="rsi_overbought",
                        title=f"RSI {rsi:.1f} (overbought)",
                        detail="Momentum is hot — watch out for a short-term pullback.",
                        why="RSI above 70 means recent up-days heavily outpaced down-days. Strong trends can stay overbought, so waiting for a dip or using a smaller size reduces regret.",
                        tone=tone,
                    )
                )
            elif side_u == "SELL" and rsi <= float(cfg["rsi_oversold"]):
                checks.append(
                    _fmt_check(
                        severity="info",
                        code="rsi_oversold",
                        title=f"RSI {rsi:.1f} (oversold)",
                        detail="Selling after a steep drop — check if your thesis broke.",
                        why="RSI below 30 signals heavy recent selling pressure, which sometimes precedes short bounces. If you're exiting due to a stop-loss plan, sticking to your rule is still good discipline.",
                        tone=tone,
                    )
                )
        if sma20 and sma20 > 0:
            dist_pct = ((price - sma20) / sma20) * 100.0
            if side_u == "BUY" and dist_pct >= 5.0:
                checks.append(
                    _fmt_check(
                        severity="info",
                        code="extended_above_sma",
                        title=f"{dist_pct:+.1f}% above SMA 20",
                        detail=f"Price is stretched above its 20-bar average (₹{sma20:.2f}).",
                        why="Stocks often pause or pull back toward their 20-bar average after quick rallies. Chasing stretched prices gives you a worse risk/reward entry.",
                        tone=tone,
                    )
                )

    # 6. Journal hygiene
    if not str(note or "").strip() and not str(tag or "").strip():
        checks.append(
            _fmt_check(
                severity="info",
                code="journal_empty",
                title="Add a tag or note",
                detail="Recording why you took this trade helps review mistakes later.",
                why="A one-line thesis (e.g. 'dip near SMA20' + tag 'swing') lets you compare which ideas actually make money over time instead of relying on memory.",
                tone=tone,
            )
        )

    # Positive confirmation if clean
    if not any(c["severity"] in ("warn", "risk") for c in checks):
        checks.insert(
            0,
            _fmt_check(
                severity="ok",
                code="looks_balanced",
                title="Risk profile looks balanced",
                detail="Position sizing and costs are within your Coach guardrails.",
                why="Good trades start with controlled risk before you even think about upside.",
                tone=tone,
            ),
        )

    # Socratic prompt
    socratic = ""
    if cfg["socratic_prompts"]:
        if side_u == "BUY":
            if otype_u == "LIMIT":
                socratic = "If this LIMIT doesn't fill today, will you stay patient or chase it higher?"
            elif otype_u == "SL":
                socratic = "What confirms momentum once your stop-loss trigger fires?"
            else:
                socratic = "At what price would you admit this trade idea is wrong?"
        else:
            socratic = "Are you selling because your plan played out, or reacting to noise?"

    return {
        "enabled": True,
        "tone": tone,
        "score": _score_from_checks(checks),
        "checks": checks,
        "socratic_prompt": socratic,
    }


def explain_chart(
    *,
    symbol: str,
    interval: str,
    candles: list[dict[str, Any]] | None,
    quote: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = normalize_coach_config(config)
    tone = cfg["tone"]
    rows = candles or []
    closes = [float(c["close"]) for c in rows if c.get("close") is not None]
    if len(closes) < 5:
        return {
            "symbol": symbol,
            "interval": interval,
            "trend": "Not enough data",
            "takeaway": "Need at least 5 candles to summarize this chart.",
            "bullets": [],
            "metrics": {},
        }

    last_close = float((quote or {}).get("ltp") or closes[-1])
    sma20 = _sma(closes, 20)
    sma50 = _sma(closes, 50)
    ema20 = _ema(closes, 20)
    rsi = _rsi(closes, 14)

    lookback = rows[-20:] if len(rows) >= 20 else rows
    support = round(min(float(c["low"]) for c in lookback if c.get("low") is not None), 2)
    resistance = round(max(float(c["high"]) for c in lookback if c.get("high") is not None), 2)
    vols = [float(c.get("volume") or 0.0) for c in lookback]
    avg_vol = (sum(vols[:-1]) / len(vols[:-1])) if len(vols) > 1 else 0.0
    last_vol = vols[-1] if vols else 0.0
    vol_ratio = round(last_vol / avg_vol, 2) if avg_vol > 0 else None

    # Trend classification
    if sma20 and sma50:
        if last_close > sma20 > sma50:
            trend = "Uptrend"
        elif last_close < sma20 < sma50:
            trend = "Downtrend"
        elif last_close > sma20:
            trend = "Recovering / Sideways-Up"
        else:
            trend = "Cooling / Sideways-Down"
    elif sma20:
        trend = "Above SMA 20" if last_close >= sma20 else "Below SMA 20"
    else:
        trend = "Range-bound"

    bullets: list[dict[str, Any]] = []
    if sma20:
        diff_pct = ((last_close - sma20) / sma20) * 100.0
        above = diff_pct >= 0
        bullets.append(
            _fmt_check(
                severity="ok" if above else "info",
                code="trend_sma20",
                title=f"Price is {abs(diff_pct):.1f}% {'above' if above else 'below'} SMA 20 (₹{sma20:.2f})",
                detail="Short-term buyers are in control." if above else "Short-term trend is soft or pulling back.",
                why="SMA 20 tracks the average closing price over the last 20 bars. Holding above it usually signals steady demand; falling below suggests caution.",
                tone=tone,
            )
        )
    if sma20 and sma50:
        bull_stack = sma20 > sma50
        bullets.append(
            _fmt_check(
                severity="ok" if bull_stack else "warn",
                code="ma_alignment",
                title=f"SMA 20 {'above' if bull_stack else 'below'} SMA 50 (₹{sma50:.2f})",
                detail="Medium-term structure is bullish." if bull_stack else "Medium-term structure is bearish.",
                why="When the faster 20-bar average sits above the slower 50-bar average, recent momentum is stronger than the longer baseline.",
                tone=tone,
            )
        )
    if rsi is not None:
        if rsi >= float(cfg["rsi_overbought"]):
            r_sev, r_txt = "warn", "Overbought zone — moves can pause or pull back."
        elif rsi <= float(cfg["rsi_oversold"]):
            r_sev, r_txt = "info", "Oversold zone — heavy selling may be getting stretched."
        else:
            r_sev, r_txt = "ok", "Neutral momentum — room to move either way."
        bullets.append(
            _fmt_check(
                severity=r_sev,
                code="rsi_zone",
                title=f"RSI (14) is {rsi:.1f}",
                detail=r_txt,
                why="RSI measures the speed of recent price gains vs losses on a 0–100 scale. Extremes (>70 or <30) warn that the move may be crowded.",
                tone=tone,
            )
        )
    if vol_ratio is not None:
        if vol_ratio >= 1.5:
            v_sev, v_txt = "ok", f"Unusually high volume ({vol_ratio:.1f}× recent avg)."
        elif vol_ratio <= 0.6:
            v_sev, v_txt = "info", f"Light volume ({vol_ratio:.1f}× recent avg) — weaker conviction."
        else:
            v_sev, v_txt = "info", f"Normal volume ({vol_ratio:.1f}× recent avg)."
        bullets.append(
            _fmt_check(
                severity=v_sev,
                code="volume",
                title="Volume Activity",
                detail=v_txt,
                why="Breakouts on strong volume are more reliable because more money is backing the move.",
                tone=tone,
            )
        )

    bullets.append(
        _fmt_check(
            severity="info",
            code="range",
            title=f"20-bar Range: ₹{support:.2f} – ₹{resistance:.2f}",
            detail="Recent floor (support) and ceiling (resistance).",
            why="Traders watch these levels for LIMIT entries near support or profit-taking / caution near resistance.",
            tone=tone,
        )
    )

    takeaway = (
        f"{symbol} ({interval}) is in a {trend.lower()} phase"
        + (f" with RSI {rsi:.1f}" if rsi is not None else "")
        + f", trading between ₹{support:.2f} and ₹{resistance:.2f}."
    )

    return {
        "symbol": symbol,
        "interval": interval,
        "trend": trend,
        "tone": tone,
        "takeaway": takeaway,
        "bullets": bullets,
        "metrics": {
            "last_close": round(last_close, 2),
            "sma20": sma20,
            "sma50": sma50,
            "ema20": ema20,
            "rsi": rsi,
            "support": support,
            "resistance": resistance,
            "vol_ratio": vol_ratio,
        },
    }


def build_portfolio_debrief(
    *,
    summary: dict[str, Any],
    holdings: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    symbol_breakdown: list[dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = normalize_coach_config(config)
    tone = cfg["tone"]
    equity = float(summary.get("total_equity") or 0.0)
    cash = float(summary.get("cash") or 0.0)
    invested = float(summary.get("invested") or 0.0)
    total_charges = float(summary.get("total_charges") or 0.0)
    overall_pct = float(summary.get("overall_pnl_pct") or 0.0)

    highlights: list[dict[str, Any]] = []
    watchouts: list[dict[str, Any]] = []

    # 1. Concentration
    max_wt_sym = ""
    max_wt = 0.0
    if equity > 0 and holdings:
        top = max(holdings, key=lambda h: float(h.get("current_value") or 0.0))
        max_wt_sym = str(top.get("symbol", ""))
        max_wt = (float(top.get("current_value") or 0.0) / equity) * 100.0
        if max_wt > float(cfg["max_position_pct"]):
            watchouts.append(
                _fmt_check(
                    severity="warn",
                    code="top_concentration",
                    title=f"Concentrated in {max_wt_sym} ({max_wt:.1f}%)",
                    detail=f"Above your {cfg['max_position_pct']:.0f}% guardrail.",
                    why="Trimming or adding other uncorrelated names reduces the risk of one symbol dictating your entire portfolio.",
                    tone=tone,
                )
            )
        else:
            highlights.append(
                _fmt_check(
                    severity="ok",
                    code="diversified",
                    title="Position sizing is balanced",
                    detail=f"Largest holding is {max_wt_sym} at {max_wt:.1f}%.",
                    why="No single position can sink your account on its own.",
                    tone=tone,
                )
            )

    # 2. Cash cushion
    cash_pct = (cash / equity * 100.0) if equity > 0 else 100.0
    if holdings:
        if cash_pct < 15.0:
            watchouts.append(
                _fmt_check(
                    severity="warn",
                    code="low_cash",
                    title=f"Low cash reserve ({cash_pct:.0f}%)",
                    detail="Less room to buy pullbacks or diversify.",
                    why="Keeping 15–30% cash while learning gives you dry powder to practice dip-buying and reduces emotional pressure.",
                    tone=tone,
                )
            )
        elif cash_pct > 75.0:
            watchouts.append(
                _fmt_check(
                    severity="info",
                    code="high_cash",
                    title=f"Mostly in cash ({cash_pct:.0f}%)",
                    detail="Great for safety; deploy slowly as you find setups.",
                    why="Large idle cash limits learning opportunities and lags inflation/benchmarks over time.",
                    tone=tone,
                )
            )
        else:
            highlights.append(
                _fmt_check(
                    severity="ok",
                    code="cash_balance",
                    title=f"Healthy cash buffer ({cash_pct:.0f}%)",
                    detail="Good balance between market exposure and flexibility.",
                    why="You're participating in the market while keeping reserve capital ready.",
                    tone=tone,
                )
            )

    # 3. Fee drag
    fee_drag_pct = (total_charges / invested * 100.0) if invested > 0 else 0.0
    if invested > 0:
        if fee_drag_pct >= float(cfg["fee_drag_warn_pct"]):
            watchouts.append(
                _fmt_check(
                    severity="warn",
                    code="portfolio_fee_drag",
                    title=f"Fee drag is {fee_drag_pct:.2f}%",
                    detail=f"₹{total_charges:,.2f} paid in charges on ₹{invested:,.0f} invested.",
                    why="Frequent small trades or heavy stock churning rack up STT fast. Compare ETF vs stock fee drag in the table below.",
                    tone=tone,
                )
            )
        else:
            highlights.append(
                _fmt_check(
                    severity="ok",
                    code="low_fee_drag",
                    title=f"Low fee drag ({fee_drag_pct:.3f}%)",
                    detail=f"Only ₹{total_charges:,.2f} paid in charges so far.",
                    why="Keeping costs tiny lets compounding work in your favor.",
                    tone=tone,
                )
            )

    # 4. Journal discipline
    if trades:
        documented = sum(
            1 for t in trades if str(t.get("note") or "").strip() or str(t.get("tag") or "").strip()
        )
        doc_pct = (documented / len(trades)) * 100.0
        if doc_pct >= 70.0:
            highlights.append(
                _fmt_check(
                    severity="ok",
                    code="journal_good",
                    title=f"Strong journaling ({doc_pct:.0f}%)",
                    detail=f"{documented}/{len(trades)} trades have a note or tag.",
                    why="Consistent notes let you review your decision process separately from luck.",
                    tone=tone,
                )
            )
        else:
            watchouts.append(
                _fmt_check(
                    severity="info",
                    code="journal_gap",
                    title=f"Only {doc_pct:.0f}% of trades tagged/noted",
                    detail=f"{len(trades) - documented} trade(s) have no journal context.",
                    why="Adding a quick tag like 'etf-core' or 'swing' makes post-trade review way more useful.",
                    tone=tone,
                )
            )

    # 5. Overall score
    sells = [t for t in trades if t.get("side") == "SELL"]
    wins = sum(1 for t in sells if float(t.get("realized_pnl") or 0.0) > 0)
    win_rate = round((wins / len(sells)) * 100.0, 1) if sells else None
    all_items = highlights + watchouts
    score = _score_from_checks(all_items)
    grade = _grade_from_score(score)

    headline = (
        f"Portfolio is {overall_pct:+.2f}% overall"
        + (f" across {len(holdings)} open position(s)" if holdings else " — place your first paper trade to start learning.")
    )

    return {
        "tone": tone,
        "score": score,
        "grade": grade,
        "headline": headline,
        "highlights": highlights,
        "watchouts": watchouts,
        "metrics": {
            "cash_pct": round(cash_pct, 1),
            "max_weight_pct": round(max_wt, 1),
            "max_weight_symbol": max_wt_sym,
            "fee_drag_pct": round(fee_drag_pct, 3),
            "win_rate_pct": win_rate,
            "closed_sells": len(sells),
        },
    }


# ---------------------------------------------------------------------------
# Phase 2: Conversational Co-Pilot (OpenRouter / DeepSeek & compatible LLMs)
# ---------------------------------------------------------------------------

DEFAULT_PROVIDER_URLS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "local": "http://127.0.0.1:11434/v1/chat/completions",
}


class CoachLLMError(RuntimeError):
    """Raised when the configured LLM backend fails or is missing credentials."""


def _validate_llm_url(url: str, *, allow_private: bool = False) -> str:
    """Reject unsafe LLM base URLs (non-http(s), credentials, metadata/link-local, or private IPs for remote providers)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise CoachLLMError(f"Unsupported LLM URL scheme '{parsed.scheme}'. Use http or https.")
    if parsed.username or parsed.password:
        raise CoachLLMError("LLM URL must not contain embedded credentials.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise CoachLLMError("LLM URL must include a hostname.")
    if host in ("metadata.google.internal", "metadata.goog"):
        raise CoachLLMError("LLM URL host is not allowed.")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise CoachLLMError(f"LLM URL IP address '{ip}' is not allowed.")
        if not allow_private and (ip.is_private or ip.is_loopback or ip.is_reserved):
            raise CoachLLMError(f"Remote LLM provider URL must not target private/loopback IP '{ip}'.")
    elif not allow_private and host in ("localhost", "localhost.localdomain"):
        raise CoachLLMError("Remote LLM provider URL must not target localhost.")
    return url


def _normalize_chat_url(provider: str, base_url: str) -> str:
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_PROVIDER_URLS.get(provider, DEFAULT_PROVIDER_URLS["openrouter"])
    if provider == "anthropic":
        if raw.endswith("/messages"):
            url = raw
        elif raw.endswith("/v1"):
            url = f"{raw}/messages"
        else:
            url = raw
    elif raw.endswith("/chat/completions"):
        url = raw
    elif raw.endswith("/v1"):
        url = f"{raw}/chat/completions"
    else:
        url = f"{raw}/v1/chat/completions"
    return _validate_llm_url(url, allow_private=(provider == "local"))


def _models_url_from_base(base_url: str) -> str:
    raw = (base_url or "").strip().rstrip("/")
    if raw.endswith("/chat/completions"):
        return raw[: -len("/chat/completions")] + "/models"
    if raw.endswith("/models"):
        return raw
    if raw.endswith("/v1"):
        return f"{raw}/models"
    return f"{raw}/v1/models"


LOCAL_SERVER_PRESETS: tuple[tuple[str, str], ...] = (
    ("Ollama", "http://127.0.0.1:11434/v1"),
    ("LM Studio", "http://127.0.0.1:1234/v1"),
    ("llama.cpp / vLLM", "http://127.0.0.1:8080/v1"),
)


def discover_local_models(custom_base_url: str = "", timeout: float = 1.5) -> list[dict[str, Any]]:
    """Probe local OpenAI-compatible servers and return reachable status + model IDs."""
    targets: list[tuple[str, str]] = list(LOCAL_SERVER_PRESETS)
    custom = (custom_base_url or "").strip().rstrip("/")
    if custom and all(custom != u for _, u in targets):
        targets.insert(0, ("Custom", custom))

    results: list[dict[str, Any]] = []
    for name, base in targets:
        try:
            models_url = _validate_llm_url(_models_url_from_base(base), allow_private=True)
            chat_url = _normalize_chat_url("local", base)
        except CoachLLMError as exc:
            results.append(
                {
                    "name": name,
                    "base_url": base,
                    "chat_url": "",
                    "reachable": False,
                    "models": [],
                    "error": str(exc),
                }
            )
            continue
        try:
            resp = requests.get(models_url, timeout=timeout)
            if resp.status_code >= 400:
                results.append(
                    {
                        "name": name,
                        "base_url": base,
                        "chat_url": chat_url,
                        "reachable": False,
                        "models": [],
                        "error": f"HTTP {resp.status_code}",
                    }
                )
                continue
            payload = resp.json() if resp.content else {}
            data = payload.get("data") if isinstance(payload, dict) else None
            model_ids = [
                str(item.get("id"))
                for item in (data or [])
                if isinstance(item, dict) and item.get("id")
            ]
            results.append(
                {
                    "name": name,
                    "base_url": base,
                    "chat_url": chat_url,
                    "reachable": True,
                    "models": model_ids,
                }
            )
        except Exception:
            results.append(
                {
                    "name": name,
                    "base_url": base,
                    "chat_url": chat_url,
                    "reachable": False,
                    "models": [],
                }
            )
    return results


def build_chat_context(
    *,
    summary: dict[str, Any],
    holdings: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    pending_orders: list[dict[str, Any]] | None = None,
    market_status: dict[str, Any] | None = None,
    active_symbol: str = "",
    active_interval: str = "day",
    active_quote: dict[str, Any] | None = None,
    chart_explain: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a compact, transparent snapshot of account & chart state for the LLM."""
    cfg = normalize_coach_config(config)
    compact_holdings = [
        {
            "symbol": h.get("symbol"),
            "qty": h.get("qty"),
            "avg_price": h.get("avg_price"),
            "ltp": h.get("ltp"),
            "current_value": h.get("current_value"),
            "pnl": h.get("pnl"),
            "pnl_pct": h.get("pnl_pct"),
        }
        for h in (holdings or [])[:20]
    ]
    compact_trades = [
        {
            "id": t.get("id"),
            "timestamp": str(t.get("timestamp", ""))[:19],
            "side": t.get("side"),
            "symbol": t.get("symbol"),
            "qty": t.get("qty"),
            "price": t.get("price"),
            "charges": t.get("charges"),
            "realized_pnl": t.get("realized_pnl") if t.get("side") == "SELL" else None,
            "tag": t.get("tag") or "",
            "note": str(t.get("note") or "")[:120],
        }
        for t in (trades or [])[:12]
    ]
    return {
        "mode": "PAPER_TRADING",
        "market_status": {
            "status": (market_status or {}).get("status", "UNKNOWN"),
            "ist_time": (market_status or {}).get("ist_time", ""),
        },
        "portfolio": {
            "starting_cash": summary.get("starting_cash"),
            "total_equity": summary.get("total_equity"),
            "cash": summary.get("cash"),
            "invested": summary.get("invested"),
            "unrealized_pnl": summary.get("unrealized_pnl"),
            "realized_pnl": summary.get("realized_pnl"),
            "total_charges": summary.get("total_charges"),
            "overall_pnl_pct": summary.get("overall_pnl_pct"),
        },
        "holdings": compact_holdings,
        "pending_orders": [
            {
                "id": o.get("id"),
                "order_type": o.get("order_type"),
                "side": o.get("side"),
                "symbol": o.get("symbol"),
                "qty": o.get("qty"),
                "price": o.get("price"),
            }
            for o in (pending_orders or [])[:10]
        ],
        "recent_trades": compact_trades,
        "active_chart": {
            "symbol": active_symbol,
            "interval": active_interval,
            "ltp": (active_quote or {}).get("ltp"),
            "change_pct": (active_quote or {}).get("change_pct"),
            "trend": (chart_explain or {}).get("trend"),
            "metrics": (chart_explain or {}).get("metrics") or {},
        },
        "guardrails": {
            "max_position_pct": cfg["max_position_pct"],
            "fee_drag_warn_pct": cfg["fee_drag_warn_pct"],
            "cash_deploy_warn_pct": cfg["cash_deploy_warn_pct"],
            "rsi_overbought": cfg["rsi_overbought"],
            "rsi_oversold": cfg["rsi_oversold"],
        },
    }


def build_system_prompt(config: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> str:
    cfg = normalize_coach_config(config)
    tone_inst = (
        "You are a patient, practical trading teacher helping a beginner learn Indian equities & ETFs "
        "(NSE/BSE, CNC delivery, Zerodha charge structure). Explain WHY concepts matter in plain English, "
        "using concrete numbers from the user's paper portfolio."
        if cfg["tone"] == "teacher"
        else "You are a concise, no-nonsense risk manager reviewing paper trades. Reply in tight, direct bullets "
        "focusing on sizing, fee drag, risk/reward, and discipline. Skip fluff."
    )
    rules = (
        "Rules:\n"
        "- This is strictly a PAPER_TRADING simulator for learning. Never claim to place live or paper orders.\n"
        "- Do not give guaranteed return promises or financial advice; frame suggestions as learning experiments.\n"
        "- Cite exact numbers from the provided JSON context (never invent prices, holdings, or P&L).\n"
        "- Match the user's message: if they just say hello or ask a short question, reply briefly and warmly in 2-3 lines and offer a few things to explore. Only give a full portfolio breakdown when asked.\n"
        "- Keep responses concise, structured, and easy to scan (clean markdown, no emojis).\n"
        "- When recommending a concrete simulated paper trade, include ONE fenced block using language `paper-action` with strict JSON so the UI can show a confirmable Accept Suggestion button (the user will always review and confirm in a modal before anything runs):\n"
        "```paper-action\n"
        '{"symbol":"NSE:NIFTYBEES","side":"BUY","order_type":"LIMIT","qty":5,"price":260.0,"tag":"coach","note":"Short note","reason":"Brief reason"}\n'
        "```\n"
        "  Valid fields: symbol (NSE:/BSE:), side (BUY/SELL), order_type (MARKET/LIMIT/SL/LIMIT_SIM), qty (positive integer), price (number, optional for MARKET), tag, note, reason. Never claim it has already been placed."
    )
    ctx_block = ""
    if context is not None:
        ctx_block = "\n\nCurrent paper-kite context (JSON):\n" + json.dumps(context, ensure_ascii=False)
    return f"{tone_inst}\n\n{rules}{ctx_block}"


def call_llm_chat(
    *,
    messages: list[dict[str, str]],
    config: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    api_key: str = "",
    base_url: str = "",
    timeout: float = 45.0,
) -> dict[str, Any]:
    cfg = normalize_coach_config(config)
    provider = cfg["llm_provider"]
    model = cfg["llm_model"]
    key = (api_key or "").strip()
    url = _normalize_chat_url(provider, base_url)

    if provider != "local" and not key:
        raise CoachLLMError(
            f"No API key configured for {provider}. Add it in Settings → Coach (stored in ~/.config/paper-kite/coach.env)."
        )

    clean_msgs: list[dict[str, str]] = []
    for m in messages[-14:]:
        role = str(m.get("role", "")).strip().lower()
        content = str(m.get("content", "")).strip()
        if role in ("user", "assistant") and content:
            clean_msgs.append({"role": role, "content": content[:4000]})
    if not clean_msgs or clean_msgs[-1]["role"] != "user":
        raise ValueError("Last message must be a non-empty user message.")

    sys_prompt = build_system_prompt(cfg, context)

    try:
        if provider == "anthropic":
            headers = {
                "Content-Type": "application/json",
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
            }
            payload = {
                "model": model,
                "max_tokens": 900,
                "system": sys_prompt,
                "messages": clean_msgs,
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            resp.encoding = "utf-8"
            data = resp.json() if resp.content else {}
            if resp.status_code >= 400:
                err_msg = (data.get("error") or {}).get("message") if isinstance(data, dict) else resp.text
                raise CoachLLMError(f"{provider} HTTP {resp.status_code}: {str(err_msg)[:240]}")
            blocks = data.get("content") or []
            reply = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
            usage = data.get("usage") or {}
        else:
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            if provider == "openrouter":
                headers["HTTP-Referer"] = "https://paper-kite.local"
                headers["X-Title"] = "paper-kite"
            payload = {
                "model": model,
                "messages": [{"role": "system", "content": sys_prompt}, *clean_msgs],
                "temperature": 0.4,
                "max_tokens": 900,
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            resp.encoding = "utf-8"
            data = resp.json() if resp.content else {}
            if resp.status_code >= 400:
                err_obj = data.get("error") if isinstance(data, dict) else None
                err_msg = err_obj.get("message") if isinstance(err_obj, dict) else (err_obj or resp.text)
                raise CoachLLMError(f"{provider} HTTP {resp.status_code}: {str(err_msg)[:240]}")
            choices = data.get("choices") or []
            if not choices:
                raise CoachLLMError(f"{provider} returned no choices.")
            reply = str((choices[0].get("message") or {}).get("content") or "").strip()
            usage = data.get("usage") or {}
    except CoachLLMError:
        raise
    except requests.RequestException as exc:
        raise CoachLLMError(f"Network error contacting {provider}: {exc}") from exc
    except Exception as exc:
        raise CoachLLMError(f"Unexpected LLM error: {exc}") from exc

    if not reply:
        raise CoachLLMError(f"{provider} returned an empty response.")

    return {
        "reply": reply,
        "provider": provider,
        "model": data.get("model") or model,
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens") or usage.get("input_tokens"),
            "completion_tokens": usage.get("completion_tokens") or usage.get("output_tokens"),
        },
    }


def fetch_openrouter_key_usage(api_key: str, *, timeout: float = 10.0) -> dict[str, Any]:
    """Fetch live usage & spend cap info for the configured OpenRouter API key."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError("No OpenRouter API key configured.")
    resp = requests.get(
        "https://openrouter.ai/api/v1/auth/key",
        headers={"Authorization": f"Bearer {key}"},
        timeout=timeout,
    )
    if resp.status_code == 401:
        raise RuntimeError("OpenRouter API key was rejected (401 Unauthorized).")
    if resp.status_code >= 400:
        raise RuntimeError(f"OpenRouter usage error ({resp.status_code}): {resp.text[:240]}")
    payload = resp.json()
    data = payload.get("data") if isinstance(payload, dict) else {}
    if not isinstance(data, dict):
        data = {}

    def _num(val: Any) -> float | None:
        if val is None or val == "":
            return None
        try:
            return round(float(val), 6)
        except (TypeError, ValueError):
            return None

    return {
        "label": str(data.get("label") or ""),
        "usage": _num(data.get("usage")) or 0.0,
        "usage_daily": _num(data.get("usage_daily")),
        "usage_weekly": _num(data.get("usage_weekly")),
        "usage_monthly": _num(data.get("usage_monthly")),
        "limit": _num(data.get("limit")),
        "limit_remaining": _num(data.get("limit_remaining")),
        "is_free_tier": bool(data.get("is_free_tier", False)),
    }


def stream_llm_chat(
    *,
    messages: list[dict[str, str]],
    config: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    api_key: str = "",
    base_url: str = "",
    timeout: float = 60.0,
):
    """Yield SSE event dicts: {'type': 'meta'|'delta'|'done'|'error', ...}."""
    cfg = normalize_coach_config(config)
    provider = cfg["llm_provider"]
    model = cfg["llm_model"]
    key = (api_key or "").strip()
    url = _normalize_chat_url(provider, base_url)

    if provider != "local" and not key:
        yield {
            "type": "error",
            "error": (
                f"No API key configured for {provider}. Add it in Settings → Coach "
                "(stored in ~/.config/paper-kite/coach.env)."
            ),
        }
        return

    clean_msgs: list[dict[str, str]] = []
    for m in messages[-14:]:
        role = str(m.get("role", "")).strip().lower()
        content = str(m.get("content", "")).strip()
        if role in ("user", "assistant") and content:
            clean_msgs.append({"role": role, "content": content[:4000]})
    if not clean_msgs or clean_msgs[-1]["role"] != "user":
        yield {"type": "error", "error": "Last message must be a non-empty user message."}
        return

    sys_prompt = build_system_prompt(cfg, context)
    yield {"type": "meta", "provider": provider, "model": model}

    try:
        if provider == "anthropic":
            headers = {
                "Content-Type": "application/json",
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
            }
            payload = {
                "model": model,
                "max_tokens": 900,
                "stream": True,
                "system": sys_prompt,
                "messages": clean_msgs,
            }
        else:
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            if provider == "openrouter":
                headers["HTTP-Referer"] = "https://paper-kite.local"
                headers["X-Title"] = "paper-kite"
            payload = {
                "model": model,
                "messages": [{"role": "system", "content": sys_prompt}, *clean_msgs],
                "temperature": 0.4,
                "max_tokens": 900,
                "stream": True,
            }

        with requests.post(url, headers=headers, json=payload, timeout=timeout, stream=True) as resp:
            resp.encoding = "utf-8"
            if resp.status_code >= 400:
                body_text = ""
                try:
                    data = resp.json()
                    err_obj = data.get("error") if isinstance(data, dict) else None
                    body_text = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj or "")
                except Exception:
                    body_text = resp.text
                yield {"type": "error", "error": f"{provider} HTTP {resp.status_code}: {body_text[:240]}"}
                return

            actual_model = model
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk, dict) and chunk.get("model"):
                    actual_model = str(chunk["model"])
                if provider == "anthropic":
                    if chunk.get("type") == "content_block_delta":
                        delta = (chunk.get("delta") or {}).get("text")
                        if delta:
                            yield {"type": "delta", "text": str(delta)}
                else:
                    choices = chunk.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content")
                        if delta:
                            yield {"type": "delta", "text": str(delta)}
            yield {"type": "done", "provider": provider, "model": actual_model}
    except requests.RequestException as exc:
        yield {"type": "error", "error": f"Network error contacting {provider}: {exc}"}
    except Exception as exc:
        yield {"type": "error", "error": f"Unexpected streaming error: {exc}"}
