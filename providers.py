"""Pluggable market data providers for paper-kite.

Supports:
  - `auto`  (default): Uses Zerodha `kite` CLI if installed & available,
                       otherwise falls back to free delayed Yahoo Finance data.
  - `yahoo`: Free delayed NSE/BSE quotes & candles via Yahoo Finance (no API key).
  - `demo` : Offline synthetic prices & candles for instant sandboxes/tests.
  - `kite` : Read-only Zerodha `kite` CLI (live market data + exact fee API).

All providers return Kite-compatible quote/candle/charge structures so the web
UI, CLI, and MCP server share one uniform contract.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import shutil
import time
from typing import Any

import requests

import config

_ETF_SUFFIXES = ("BEES", "ETF", "IETF", "CASE", "GOLD", "SILVER", "LIQUID", "ADD")

_DEMO_BASE_PRICES: dict[str, float] = {
    "NSE:NIFTYBEES": 265.40,
    "NSE:JUNIORBEES": 712.80,
    "NSE:GOLDBEES": 68.55,
    "NSE:HDFCBANK": 1742.50,
    "NSE:ICICIBANK": 1286.30,
    "NSE:INFY": 1894.15,
    "NSE:TCS": 4125.60,
    "NSE:RELIANCE": 1268.90,
    "NSE:SBIN": 842.20,
    "BSE:TCS": 4124.80,
}

_YAHOO_INTERVAL_MAP = {
    "5minute": ("5m", "5d"),
    "15minute": ("15m", "1mo"),
    "60minute": ("60m", "1mo"),
    "day": ("1d", "6mo"),
}

_YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; paper-kite/1.0; self-hosted)",
    "Accept": "application/json",
}


def _is_etf_symbol(tradingsymbol: str) -> bool:
    ts = tradingsymbol.upper()
    return any(ts.endswith(suf) for suf in _ETF_SUFFIXES)


def estimate_zerodha_cnc_charges(symbol: str, side: str, qty: int, price: float) -> dict[str, Any]:
    """Pure-Python Zerodha equity delivery (CNC) charge estimator.

    Matches published Indian equity CNC statutory rates (₹0 brokerage):
      - STT: 0.1% on buy & sell for equities; 0.001% on sell only for ETFs
      - Stamp duty: 0.015% on buy only
      - Exchange txn charge: 0.00297% (NSE) / 0.00375% (BSE)
      - SEBI turnover charge: ₹10 / crore (0.0001%)
      - GST: 18% on (brokerage + exchange txn + SEBI charge)
    """
    norm = config.validate_symbol(symbol)
    exchange, tradingsymbol = norm.split(":", 1)
    side_up = side.upper()
    turnover = float(price) * int(qty)

    brokerage = 0.0
    if _is_etf_symbol(tradingsymbol):
        stt = turnover * 0.00001 if side_up == "SELL" else 0.0
    else:
        stt = turnover * 0.001

    stamp_duty = turnover * 0.00015 if side_up == "BUY" else 0.0
    ex_rate = 0.0000375 if exchange == "BSE" else 0.0000297
    exchange_txn = turnover * ex_rate
    sebi_fee = turnover * 0.000001
    gst = (brokerage + exchange_txn + sebi_fee) * 0.18
    total = brokerage + stt + stamp_duty + exchange_txn + sebi_fee + gst

    return {
        "brokerage": round(brokerage, 2),
        "transaction_tax": round(stt, 2),
        "stamp_duty": round(stamp_duty, 2),
        "exchange_turnover_charge": round(exchange_txn, 2),
        "sebi_turnover_charge": round(sebi_fee, 4),
        "gst": {"total": round(gst, 2)},
        "total": round(total, 2),
        "source": "estimated_cnc",
    }


def _symbol_to_yahoo(symbol: str) -> str:
    norm = config.validate_symbol(symbol)
    exchange, tradingsymbol = norm.split(":", 1)
    suffix = ".BO" if exchange == "BSE" else ".NS"
    return f"{tradingsymbol}{suffix}"


def _stable_token(symbol: str) -> int:
    digest = hashlib.sha256(symbol.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % 9_000_000 + 100_000


class MarketDataProvider:
    name: str = "base"
    label: str = "Unknown"
    delayed: bool = False

    def fetch_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        raise NotImplementedError

    def fetch_ltps(self, symbols: list[str]) -> dict[str, float]:
        quotes = self.fetch_quotes(symbols)
        return {sym: float(q["last_price"]) for sym, q in quotes.items() if "last_price" in q}

    def fetch_candles(self, symbol: str, interval: str = "day") -> list[dict[str, Any]]:
        raise NotImplementedError

    def fetch_charges(self, symbol: str, side: str, qty: int, price: float) -> dict[str, Any]:
        return estimate_zerodha_cnc_charges(symbol, side, qty, price)

    def info(self) -> dict[str, Any]:
        freshness = "synthetic" if self.name == "demo" else ("delayed" if self.delayed else "live")
        return {
            "name": self.name,
            "label": self.label,
            "delayed": self.delayed,
            "freshness": freshness,
            "available": True,
        }


class DemoProvider(MarketDataProvider):
    """Offline synthetic market data provider for zero-network demos and tests."""

    name = "demo"
    label = "Demo Mode (Offline)"
    delayed = True

    def _base_price(self, symbol: str) -> float:
        norm = config.validate_symbol(symbol)
        if norm in _DEMO_BASE_PRICES:
            return _DEMO_BASE_PRICES[norm]
        seed = _stable_token(norm)
        return round(150.0 + (seed % 2800), 2)

    def _live_price(self, symbol: str) -> float:
        base = self._base_price(symbol)
        # Gentle deterministic oscillation over time so UI looks alive without randomness
        bucket = int(time.time() // 15)
        phase = (_stable_token(symbol) % 360) + bucket * 0.35
        delta = math.sin(phase) * 0.0045
        return round(base * (1.0 + delta), 2)

    def fetch_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        now_str = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        out: dict[str, dict[str, Any]] = {}
        for raw in symbols:
            sym = config.validate_symbol(raw)
            base = self._base_price(sym)
            ltp = self._live_price(sym)
            prev_close = round(base * 0.996, 2)
            open_px = round(base * 0.998, 2)
            high_px = round(max(open_px, ltp, prev_close) * 1.008, 2)
            low_px = round(min(open_px, ltp, prev_close) * 0.992, 2)
            out[sym] = {
                "instrument_token": _stable_token(sym),
                "last_price": ltp,
                "volume": 100_000 + (_stable_token(sym) % 900_000),
                "ohlc": {
                    "open": open_px,
                    "high": high_px,
                    "low": low_px,
                    "close": prev_close,
                },
                "upper_circuit_limit": round(prev_close * 1.20, 2),
                "lower_circuit_limit": round(prev_close * 0.80, 2),
                "last_trade_time": now_str,
            }
        return out

    def fetch_candles(self, symbol: str, interval: str = "day") -> list[dict[str, Any]]:
        sym = config.validate_symbol(symbol)
        base = self._base_price(sym)
        seed = _stable_token(sym)
        count = 120 if interval == "day" else 80
        now = dt.datetime.now(dt.timezone.utc)
        step_minutes = {"5minute": 5, "15minute": 15, "60minute": 60}.get(interval, 1440)

        candles: list[dict[str, Any]] = []
        price = base * 0.92
        for i in range(count, 0, -1):
            drift = math.sin((i + seed) * 0.23) * 0.011 + 0.0007
            open_px = round(price, 2)
            close_px = round(max(1.0, open_px * (1.0 + drift)), 2)
            high_px = round(max(open_px, close_px) * (1.0 + abs(math.cos(i + seed)) * 0.009), 2)
            low_px = round(min(open_px, close_px) * (1.0 - abs(math.sin(i + seed)) * 0.009), 2)
            vol = int(50_000 + abs(math.sin(i * 0.7 + seed)) * 450_000)
            if interval == "day":
                ts = (now - dt.timedelta(days=i)).strftime("%Y-%m-%d")
            else:
                ts = int((now - dt.timedelta(minutes=i * step_minutes)).timestamp())
            candles.append(
                {"time": ts, "open": open_px, "high": high_px, "low": low_px, "close": close_px, "volume": float(vol)}
            )
            price = close_px
        return candles


class YahooProvider(MarketDataProvider):
    """Free delayed NSE/BSE market data using Yahoo Finance public chart API."""

    name = "yahoo"
    label = "Delayed · Yahoo Finance"
    delayed = True

    def _fetch_chart(self, symbol: str, yf_interval: str, yf_range: str) -> dict[str, Any]:
        yf_sym = _symbol_to_yahoo(symbol)
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yf_sym}"
        resp = requests.get(
            url,
            params={"interval": yf_interval, "range": yf_range, "includePrePost": "false"},
            headers=_YAHOO_HEADERS,
            timeout=10,
        )
        if resp.status_code == 404:
            raise ValueError(f"Symbol {symbol} ({yf_sym}) not found on Yahoo Finance.")
        resp.raise_for_status()
        payload = resp.json()
        results = (payload.get("chart") or {}).get("result") or []
        if not results:
            err = (payload.get("chart") or {}).get("error") or {}
            raise ValueError(err.get("description") or f"No market data returned for {symbol}.")
        return results[0]

    def fetch_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for raw in symbols:
            sym = config.validate_symbol(raw)
            try:
                res = self._fetch_chart(sym, "1d", "5d")
            except Exception:
                continue
            meta = res.get("meta") or {}
            ltp = float(meta.get("regularMarketPrice") or 0.0)
            prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or ltp)
            indicators = ((res.get("indicators") or {}).get("quote") or [{}])[0]
            opens = [x for x in (indicators.get("open") or []) if x is not None]
            highs = [x for x in (indicators.get("high") or []) if x is not None]
            lows = [x for x in (indicators.get("low") or []) if x is not None]
            vols = [x for x in (indicators.get("volume") or []) if x is not None]
            open_px = float(opens[-1]) if opens else float(meta.get("regularMarketOpen") or prev_close)
            high_px = float(meta.get("regularMarketDayHigh") or (highs[-1] if highs else ltp))
            low_px = float(meta.get("regularMarketDayLow") or (lows[-1] if lows else ltp))
            volume = int(meta.get("regularMarketVolume") or (vols[-1] if vols else 0))
            mkt_time = meta.get("regularMarketTime")
            last_trade_time = (
                dt.datetime.fromtimestamp(int(mkt_time), tz=dt.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                if mkt_time
                else ""
            )
            out[sym] = {
                "instrument_token": _stable_token(sym),
                "last_price": round(ltp, 2),
                "volume": volume,
                "ohlc": {
                    "open": round(open_px, 2),
                    "high": round(high_px, 2),
                    "low": round(low_px, 2),
                    "close": round(prev_close, 2),
                },
                "upper_circuit_limit": 0,
                "lower_circuit_limit": 0,
                "last_trade_time": last_trade_time,
            }
        return out

    def fetch_candles(self, symbol: str, interval: str = "day") -> list[dict[str, Any]]:
        sym = config.validate_symbol(symbol)
        yf_interval, yf_range = _YAHOO_INTERVAL_MAP.get(interval, ("1d", "6mo"))
        res = self._fetch_chart(sym, yf_interval, yf_range)
        timestamps = res.get("timestamp") or []
        quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []

        parsed: list[dict[str, Any]] = []
        seen: set[Any] = set()
        for i, ts in enumerate(timestamps):
            if i >= len(closes) or opens[i] is None or highs[i] is None or lows[i] is None or closes[i] is None:
                continue
            if interval == "day":
                t_val: Any = dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d")
            else:
                t_val = int(ts)
            if t_val in seen:
                continue
            seen.add(t_val)
            vol = volumes[i] if i < len(volumes) and volumes[i] is not None else 0
            parsed.append(
                {
                    "time": t_val,
                    "open": round(float(opens[i]), 2),
                    "high": round(float(highs[i]), 2),
                    "low": round(float(lows[i]), 2),
                    "close": round(float(closes[i]), 2),
                    "volume": float(vol),
                }
            )
        parsed.sort(key=lambda x: x["time"])
        return parsed


class KiteProvider(MarketDataProvider):
    """Read-only Zerodha Kite CLI provider (live NSE/BSE quotes & exact charges)."""

    name = "kite"
    label = "Live · Kite CLI"
    delayed = False

    def __init__(self) -> None:
        import paper

        self._paper = paper
        self._token_cache: dict[str, int] = {}

    def fetch_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        norm = [config.validate_symbol(s) for s in symbols if s.strip()]
        if not norm:
            return {}
        data = self._paper.fetch_quotes(norm)
        for s, q in data.items():
            if isinstance(q, dict) and q.get("instrument_token"):
                self._token_cache[s] = int(q["instrument_token"])
        return data

    def fetch_candles(self, symbol: str, interval: str = "day") -> list[dict[str, Any]]:
        norm = config.validate_symbol(symbol)
        days_map = {"5minute": 5, "15minute": 10, "60minute": 30, "day": 180}
        if interval not in days_map:
            interval = "day"
        token = self._token_cache.get(norm)
        if not token:
            quotes = self.fetch_quotes([norm])
            q = quotes.get(norm)
            if not q or not q.get("instrument_token"):
                raise ValueError(f"Could not find instrument token for {norm}")
            token = int(q["instrument_token"])
            self._token_cache[norm] = token

        end_dt = dt.datetime.now()
        start_dt = end_dt - dt.timedelta(days=days_map[interval])
        raw = self._paper.run_kite_json(
            [
                "historical",
                "candles",
                "--instrument-token",
                str(token),
                "--interval",
                interval,
                "--from",
                start_dt.strftime("%Y-%m-%d 09:00:00"),
                "--to",
                end_dt.strftime("%Y-%m-%d 16:00:00"),
            ]
        )
        candles_raw = raw.get("candles", []) if isinstance(raw, dict) else []
        parsed: list[dict[str, Any]] = []
        seen_times: set[Any] = set()
        for row in candles_raw:
            if len(row) < 6:
                continue
            ts_str, o, h, l, c, vol = row[:6]
            if interval == "day":
                t_val: Any = str(ts_str)[:10]
            else:
                parsed_dt = dt.datetime.strptime(str(ts_str), "%Y-%m-%dT%H:%M:%S%z")
                t_val = int(parsed_dt.timestamp())
            if t_val in seen_times:
                continue
            seen_times.add(t_val)
            parsed.append(
                {
                    "time": t_val,
                    "open": float(o),
                    "high": float(h),
                    "low": float(l),
                    "close": float(c),
                    "volume": float(vol),
                }
            )
        parsed.sort(key=lambda x: x["time"])
        return parsed

    def fetch_charges(self, symbol: str, side: str, qty: int, price: float) -> dict[str, Any]:
        return self._paper.fetch_charges(config.validate_symbol(symbol), side, qty, price)


def create_provider(mode: str | None = None) -> MarketDataProvider:
    """Instantiate the configured market data provider."""
    selected = (mode or config.resolve_data_provider()).strip().lower()
    if selected == "demo":
        return DemoProvider()
    if selected == "yahoo":
        return YahooProvider()
    if selected == "kite":
        return KiteProvider()
    # 'auto': prefer Kite CLI only when binary is installed; otherwise Yahoo Finance.
    if shutil.which("kite"):
        return KiteProvider()
    return YahooProvider()
