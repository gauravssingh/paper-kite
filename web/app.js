const state = {
  data: null,
  activeSymbol: "NSE:NIFTYBEES",
  interval: "day",
  side: "BUY",
  chart: null,
  candleSeries: null,
  volumeSeries: null,
  markersPlugin: null,
  indSeries: {},
  rsiSeries: null,
  equityChart: null,
  equitySeries: null,
  benchSeries: null,
  lastCandles: [],
  lastCandlesKey: "",
  candlesReqSeq: 0,
  candlesAbort: null,
  activeInds: new Set(["markers"]),
  tagFilter: "",
  historyFilters: {
    search: "",
    symbol: "",
    side: "",
    entry: "",
    from: "",
    to: "",
  },
  estTimer: null,
  estReqSeq: 0,
  stateReqSeq: 0,
  coachExplainOpen: false,
  coachCheckSeq: 0,
  coachChatMessages: [],
};

const $ = (id) => document.getElementById(id);

function isMobileLayout() {
  return window.matchMedia("(max-width: 768px)").matches;
}

function resizeChartToContainer() {
  if (!state.chart) return;
  const el = $("chart-container");
  if (el && el.clientWidth > 0 && el.clientHeight > 0) {
    state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
    state.chart.timeScale().fitContent();
  }
}

function setMobileView(view) {
  if (document.body.getAttribute("data-page") === "settings") {
    closeSettingsModal();
  }
  document.body.setAttribute("data-mobile-view", view);
  document.querySelectorAll(".mnav-btn").forEach((btn) => {
    const active = btn.dataset.view === view;
    btn.classList.toggle("active", active);
    if (active) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });
  if (view === "chart" && state.chart) {
    requestAnimationFrame(resizeChartToContainer);
  }
  if (isMobileLayout()) {
    const ws = document.querySelector(".workspace");
    if (ws) ws.scrollTop = 0;
    window.scrollTo({ top: 0, behavior: "instant" });
  }
}

window.addEventListener("orientationchange", () => {
  setTimeout(resizeChartToContainer, 120);
});
window.addEventListener("resize", () => {
  if (document.body.getAttribute("data-mobile-view") === "chart" || !isMobileLayout()) {
    resizeChartToContainer();
  }
});
window.matchMedia("(max-width: 768px)").addEventListener("change", () => {
  if (state.data) {
    renderHoldings();
    renderHistory();
  }
});

const {
  escapeHtml,
  fmtINR,
  clsSign,
  pnlSignPrefix,
  validateOrderQty,
  getProviderDisplay,
  getQuoteFreshness,
} = window.PaperKiteUtils;

function applyQtyValidation(inputEl, errorEl, submitBtn) {
  if (!inputEl) return { valid: false, qty: null, error: "Quantity field missing." };
  const result = validateOrderQty(inputEl.value);
  if (result.valid) {
    inputEl.removeAttribute("aria-invalid");
    if (errorEl) {
      errorEl.textContent = "";
      errorEl.classList.add("hidden");
    }
    if (submitBtn) submitBtn.disabled = false;
  } else {
    inputEl.setAttribute("aria-invalid", "true");
    if (errorEl) {
      errorEl.textContent = result.error;
      errorEl.classList.remove("hidden");
    }
    if (submitBtn) submitBtn.disabled = true;
  }
  return result;
}

function getActiveQuote() {
  if (!state.data) return null;
  return state.data.watchlist.find((w) => w.symbol === state.activeSymbol) || null;
}

function getOwnedQty(sym) {
  if (!state.data) return 0;
  const h = state.data.holdings.find((x) => x.symbol === sym);
  return h ? h.qty : 0;
}

function setChartOverlay(message, showRetry = false) {
  const overlay = $("chart-state-overlay");
  const msgEl = $("chart-state-msg");
  const retryBtn = $("chart-retry-btn");
  if (!overlay || !msgEl) return;
  if (!message) {
    overlay.classList.add("hidden");
    return;
  }
  msgEl.textContent = message;
  if (retryBtn) retryBtn.classList.toggle("hidden", !showRetry);
  overlay.classList.remove("hidden");
}

function setChartStaleBadge(message) {
  const el = $("chart-stale-badge");
  if (!el) return;
  if (!message) {
    el.textContent = "";
    el.classList.add("hidden");
    return;
  }
  el.textContent = message;
  el.classList.remove("hidden");
}

function initChart() {
  const el = $("chart-container");
  if (!el) return false;
  if (state.chart) return true;
  if (typeof window.LightweightCharts === "undefined") {
    setChartOverlay("Chart library failed to load. Portfolio, watchlist, and order ticket remain available.", true);
    return false;
  }
  try {
    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    state.chart = LightweightCharts.createChart(el, {
      layout: {
        background: { color: "transparent" },
        textColor: isLight ? "#475569" : "#94a3b8",
      },
      grid: {
        vertLines: { color: isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)" },
        horzLines: { color: isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)" },
      },
      rightPriceScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
      timeScale: {
        borderColor: isLight ? "#e2e8f0" : "#232c3f",
        timeVisible: state.interval !== "day",
      },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    });
    state.candleSeries = state.chart.addSeries(LightweightCharts.CandlestickSeries, {
      upColor: "#10b981",
      downColor: "#ef4444",
      borderUpColor: "#10b981",
      borderDownColor: "#ef4444",
      wickUpColor: "#10b981",
      wickDownColor: "#ef4444",
    }, 0);
    state.markersPlugin = LightweightCharts.createSeriesMarkers(state.candleSeries, []);
    state.volumeSeries = state.chart.addSeries(LightweightCharts.HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "",
    }, 0);
    state.volumeSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
    });

    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(() => {
        if (state.chart && el.clientWidth > 0 && el.clientHeight > 0) {
          state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
        }
      }).observe(el);
    }
    setChartOverlay("");
    return true;
  } catch (err) {
    state.chart = null;
    state.candleSeries = null;
    state.volumeSeries = null;
    state.markersPlugin = null;
    setChartOverlay(`Chart unavailable: ${err?.message || "initialization failed"}.`, true);
    return false;
  }
}

function calcSMA(candles, period) {
  const out = [];
  let sum = 0;
  for (let i = 0; i < candles.length; i++) {
    sum += candles[i].close;
    if (i >= period) sum -= candles[i - period].close;
    if (i >= period - 1) out.push({ time: candles[i].time, value: Number((sum / period).toFixed(2)) });
  }
  return out;
}

function calcEMA(candles, period) {
  const out = [];
  if (candles.length < period) return out;
  const k = 2 / (period + 1);
  let ema = candles.slice(0, period).reduce((acc, c) => acc + c.close, 0) / period;
  out.push({ time: candles[period - 1].time, value: Number(ema.toFixed(2)) });
  for (let i = period; i < candles.length; i++) {
    ema = candles[i].close * k + ema * (1 - k);
    out.push({ time: candles[i].time, value: Number(ema.toFixed(2)) });
  }
  return out;
}

function calcRSI(candles, period = 14) {
  const out = [];
  if (candles.length <= period) return out;
  let gains = 0;
  let losses = 0;
  for (let i = 1; i <= period; i++) {
    const d = candles[i].close - candles[i - 1].close;
    if (d >= 0) gains += d;
    else losses -= d;
  }
  let avgGain = gains / period;
  let avgLoss = losses / period;
  const rs0 = avgLoss === 0 ? 100 : avgGain / avgLoss;
  out.push({ time: candles[period].time, value: Number((100 - 100 / (1 + rs0)).toFixed(2)) });
  for (let i = period + 1; i < candles.length; i++) {
    const d = candles[i].close - candles[i - 1].close;
    avgGain = (avgGain * (period - 1) + Math.max(0, d)) / period;
    avgLoss = (avgLoss * (period - 1) + Math.max(0, -d)) / period;
    const rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
    out.push({ time: candles[i].time, value: Number((100 - 100 / (1 + rs)).toFixed(2)) });
  }
  return out;
}

function renderTradeMarkers() {
  if (!state.markersPlugin) return;
  if (!state.activeInds.has("markers") || !state.lastCandles.length || !state.data) {
    state.markersPlugin.setMarkers([]);
    return;
  }
  const trades = (state.data.trades || []).filter((t) => t.symbol === state.activeSymbol);
  if (!trades.length) {
    state.markersPlugin.setMarkers([]);
    return;
  }
  const candleTimes = state.lastCandles.map((c) => c.time);
  const markers = [];
  trades.forEach((t) => {
    let targetTime = null;
    if (state.interval === "day") {
      const d = String(t.timestamp || "").slice(0, 10);
      if (candleTimes.includes(d)) targetTime = d;
    } else {
      const ts = Math.floor(new Date(t.timestamp).getTime() / 1000);
      let best = null;
      for (const ct of candleTimes) {
        if (ct <= ts) best = ct;
        else break;
      }
      if (best !== null) targetTime = best;
    }
    if (targetTime === null) return;
    const isBuy = t.side === "BUY";
    markers.push({
      time: targetTime,
      position: isBuy ? "belowBar" : "aboveBar",
      color: isBuy ? "#10b981" : "#ef4444",
      shape: isBuy ? "arrowUp" : "arrowDown",
      text: `${isBuy ? "B" : "S"} ${t.qty}@${Number(t.price).toFixed(0)}`,
    });
  });
  markers.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
  state.markersPlugin.setMarkers(markers);
}

function renderIndicators() {
  if (!state.chart) return;
  const candles = state.lastCandles || [];
  const defs = [
    { id: "sma20", color: "#3b82f6", fn: () => calcSMA(candles, 20) },
    { id: "sma50", color: "#f59e0b", fn: () => calcSMA(candles, 50) },
    { id: "ema20", color: "#a855f7", fn: () => calcEMA(candles, 20) },
  ];
  defs.forEach((d) => {
    if (state.activeInds.has(d.id) && candles.length) {
      if (!state.indSeries[d.id]) {
        state.indSeries[d.id] = state.chart.addSeries(LightweightCharts.LineSeries, {
          color: d.color,
          lineWidth: 1.5,
          priceLineVisible: false,
          lastValueVisible: true,
        }, 0);
      }
      state.indSeries[d.id].setData(d.fn());
    } else if (state.indSeries[d.id]) {
      state.chart.removeSeries(state.indSeries[d.id]);
      delete state.indSeries[d.id];
    }
  });

  // RSI (14) rendered in native Lightweight Charts v5 pane 1 (synced zoom/pan/crosshair)
  const rsiWrap = $("rsi-wrap");
  if (state.activeInds.has("rsi") && candles.length > 14) {
    if (!state.rsiSeries) {
      state.rsiSeries = state.chart.addSeries(LightweightCharts.LineSeries, {
        color: "#3b82f6",
        lineWidth: 1.5,
        title: "RSI 14",
      }, 1);
      state.rsiSeries.createPriceLine({ price: 70, color: "rgba(239,68,68,0.45)", lineStyle: 2, lineWidth: 1 });
      state.rsiSeries.createPriceLine({ price: 30, color: "rgba(16,185,129,0.45)", lineStyle: 2, lineWidth: 1 });
      if (typeof state.chart.panes === "function") {
        const panes = state.chart.panes();
        if (panes && panes[1] && typeof panes[1].setHeight === "function") {
          panes[1].setHeight(96);
        }
      }
    }
    const rsiData = calcRSI(candles, 14);
    state.rsiSeries.setData(rsiData);
    if (rsiWrap) rsiWrap.classList.remove("hidden");
    if (rsiData.length) {
      const last = rsiData[rsiData.length - 1].value;
      const vEl = $("rsi-val");
      if (vEl) {
        vEl.textContent = last.toFixed(1);
        vEl.className = last >= 70 ? "neg" : last <= 30 ? "pos" : "";
      }
    }
  } else {
    if (state.rsiSeries) {
      state.chart.removeSeries(state.rsiSeries);
      state.rsiSeries = null;
    }
    if (rsiWrap) rsiWrap.classList.add("hidden");
  }
  renderTradeMarkers();
}

async function loadCandles() {
  if (!state.chart && !initChart()) return;
  const reqSeq = ++state.candlesReqSeq;
  if (state.candlesAbort) {
    try { state.candlesAbort.abort(); } catch {}
  }
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  state.candlesAbort = controller;
  const key = `${state.activeSymbol}::${state.interval}`;
  const hasMatchingData = state.lastCandlesKey === key && state.lastCandles.length > 0;
  if (!hasMatchingData) {
    setChartOverlay("Loading chart data…", false);
    setChartStaleBadge("");
  }
  try {
    const res = await fetch(
      `/api/candles?symbol=${encodeURIComponent(state.activeSymbol)}&interval=${encodeURIComponent(state.interval)}`,
      controller ? { signal: controller.signal } : undefined
    );
    const data = await res.json();
    if (reqSeq !== state.candlesReqSeq) return;
    if (!res.ok) {
      if (data?.auth_expired) {
        renderKiteBanner({
          ok: false,
          auth_expired: true,
          message: data.error || "Provider session expired",
          reauth_cmd: data.reauth_cmd || "kite auth login",
        });
      }
      throw new Error(data.error || "Failed to load candles");
    }
    const candles = Array.isArray(data.candles) ? data.candles : [];
    if (!candles.length) {
      state.lastCandles = [];
      state.lastCandlesKey = key;
      state.candleSeries.setData([]);
      state.volumeSeries.setData([]);
      setChartStaleBadge("");
      setChartOverlay(`No chart data available for ${state.activeSymbol}.`, true);
      return;
    }
    state.lastCandles = candles;
    state.lastCandlesKey = key;
    state.candleSeries.setData(
      candles.map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }))
    );
    state.volumeSeries.setData(
      candles.map((c) => ({
        time: c.time,
        value: c.volume,
        color: c.close >= c.open ? "rgba(16,185,129,0.28)" : "rgba(239,68,68,0.28)",
      }))
    );
    state.chart.applyOptions({ timeScale: { timeVisible: state.interval !== "day" } });
    renderIndicators();
    state.chart.timeScale().fitContent();
    setChartOverlay("");
    setChartStaleBadge(data.stale ? "Stale chart data" : "");
    if (state.coachExplainOpen) fetchChartExplain();
  } catch (err) {
    if (err?.name === "AbortError" || reqSeq !== state.candlesReqSeq) return;
    console.error("Candles error:", err);
    if (hasMatchingData) {
      setChartStaleBadge(`Stale — refresh failed: ${err?.message || "network error"}`);
      setChartOverlay("");
    } else {
      setChartStaleBadge("");
      setChartOverlay(`Unable to load chart: ${err?.message || "network error"}`, true);
    }
  }
}

$("chart-retry-btn")?.addEventListener("click", async () => {
  if (!state.chart && !initChart()) return;
  await loadCandles();
});

function renderMarketStatus(ms) {
  const pill = $("market-pill");
  const txt = $("market-pill-text");
  if (!pill || !txt || !ms) return;
  const st = String(ms.status || "CLOSED").toUpperCase();
  txt.textContent = st;
  pill.className = `market-pill ${st === "OPEN" ? "open" : st === "PRE-OPEN" ? "pre-open" : "closed"}`;
  pill.title = `${ms.label || st} · ${ms.ist_time || ""}`;
}

function renderSymbolBreakdown() {
  const tbody = $("sym-breakdown-tbody");
  if (!tbody || !state.data) return;
  const rows = state.data.symbol_breakdown || [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted" style="padding:12px;text-align:center;">No symbol activity yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map(
      (r) => `
      <tr>
        <td><b>${escapeHtml(r.symbol)}</b></td>
        <td class="num">${r.trades}</td>
        <td class="num">${fmtINR(r.charges)}</td>
        <td class="num muted">${r.stt > 0 ? fmtINR(r.stt) : "—"}</td>
        <td class="num muted">${Number(r.fee_drag_pct || 0).toFixed(3)}%</td>
        <td class="num ${clsSign(r.realized_pnl)}">${fmtINR(r.realized_pnl, true)}</td>
        <td class="num ${clsSign(r.unrealized_pnl)}">${fmtINR(r.unrealized_pnl, true)}</td>
        <td class="num"><span class="pnl-pill ${clsSign(r.net_pnl)}">${fmtINR(r.net_pnl, true)}</span></td>
      </tr>`
    )
    .join("");
}

function renderEquityCurve(bench) {
  const el = $("equity-chart-container");
  if (!el || !state.data) return;
  if (typeof window.LightweightCharts === "undefined") {
    el.textContent = "Equity chart unavailable (chart library not loaded).";
    return;
  }
  const snaps = state.data.snapshots || [];
  if (!snaps.length) return;
  const isLight = document.documentElement.getAttribute("data-theme") === "light";
  try {
  if (!state.equityChart) {
    state.equityChart = LightweightCharts.createChart(el, {
      layout: { background: { color: "transparent" }, textColor: isLight ? "#475569" : "#94a3b8" },
      grid: {
        vertLines: { color: isLight ? "rgba(15,23,42,0.05)" : "rgba(148,163,184,0.06)" },
        horzLines: { color: isLight ? "rgba(15,23,42,0.05)" : "rgba(148,163,184,0.06)" },
      },
      rightPriceScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
      timeScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
      height: 150,
    });
    state.equitySeries = state.equityChart.addSeries(LightweightCharts.AreaSeries, {
      lineColor: "#3b82f6",
      topColor: "rgba(59,130,246,0.28)",
      bottomColor: "rgba(59,130,246,0.02)",
      lineWidth: 2,
    });
    state.benchSeries = state.equityChart.addSeries(LightweightCharts.LineSeries, {
      color: "#f59e0b",
      lineWidth: 1.5,
      lineStyle: 2,
    });
    const startCash = Number(state.data.summary.starting_cash || 100000);
    state.equitySeries.createPriceLine({
      price: startCash,
      color: "rgba(148,163,184,0.5)",
      lineStyle: 1,
      lineWidth: 1,
      title: "Start",
    });
    new ResizeObserver(() => {
      if (state.equityChart && el.clientWidth > 0) state.equityChart.applyOptions({ width: el.clientWidth });
    }).observe(el);
  }
  state.equitySeries.setData(snaps.map((s) => ({ time: s.date, value: Number(s.equity) })));
  if (bench && Array.isArray(bench.series) && bench.series.length) {
    state.benchSeries.setData(bench.series.map((p) => ({ time: p.date, value: Number(p.bench_equity) })));
  }
  state.equityChart.timeScale().fitContent();
  } catch (err) {
    el.textContent = `Equity chart unavailable: ${err?.message || "render error"}`;
  }
}

async function fetchBenchmark() {
  try {
    const res = await fetch("/api/benchmark?symbol=NSE:NIFTYBEES");
    const bm = await res.json();
    if (!res.ok) return;
    if ($("bm-sym")) $("bm-sym").textContent = bm.symbol || "NSE:NIFTYBEES";
    const pEl = $("bm-port-pct");
    if (pEl) {
      pEl.textContent = `${bm.portfolio_pct >= 0 ? "+" : ""}${Number(bm.portfolio_pct).toFixed(2)}%`;
      pEl.className = `bm-val mono ${clsSign(bm.portfolio_pct)}`;
    }
    const bEl = $("bm-bench-pct");
    if (bEl) {
      bEl.textContent = `${bm.benchmark_pct >= 0 ? "+" : ""}${Number(bm.benchmark_pct).toFixed(2)}%`;
      bEl.className = `bm-val mono ${clsSign(bm.benchmark_pct)}`;
    }
    const aEl = $("bm-alpha-pill");
    if (aEl) {
      aEl.textContent = `Alpha ${bm.alpha_pct >= 0 ? "+" : ""}${Number(bm.alpha_pct).toFixed(2)}%`;
      aEl.className = `pnl-pill ${clsSign(bm.alpha_pct)}`;
    }
    const wEl = $("bm-window");
    if (wEl) wEl.textContent = bm.start_date && bm.end_date ? `${bm.start_date} → ${bm.end_date}` : bm.start_date || "—";
    renderEquityCurve(bm);
  } catch {
    renderEquityCurve(null);
  }
}

function renderPendingOrders() {
  const list = (state.data && state.data.pending_orders) || [];
  if ($("p-count")) $("p-count").textContent = list.length;
  const tbody = $("pending-tbody");
  if (!tbody) return;
  if (!list.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted" style="padding:16px;text-align:center;">No pending Limit or Stop-Loss orders.</td></tr>`;
    return;
  }
  tbody.innerHTML = list
    .map(
      (o) => `
      <tr>
        <td class="muted">${escapeHtml(o.id)}</td>
        <td><span class="tag-chip">${escapeHtml(o.order_type)}</span></td>
        <td class="${o.side === "BUY" ? "pos" : "neg"}"><b>${escapeHtml(o.side)}</b></td>
        <td><b>${escapeHtml(o.symbol)}</b></td>
        <td class="num">${escapeHtml(o.qty)}</td>
        <td class="num">${Number(o.price).toFixed(2)}</td>
        <td class="num">${o.ltp ? Number(o.ltp).toFixed(2) : "—"}</td>
        <td>${o.tag ? `<span class="tag-chip">${escapeHtml(o.tag)}</span>` : "—"}</td>
        <td class="num"><button class="btn-mini" data-cancel-pending="${escapeHtml(o.id)}">Cancel</button></td>
      </tr>`
    )
    .join("");
  tbody.querySelectorAll("[data-cancel-pending]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/pending/cancel", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: Number(btn.dataset.cancelPending) }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Cancel failed");
        await fetchState();
      } catch (err) {
        showToast(err.message, false);
      }
    });
  });
}

function renderTopMetrics() {
  const s = state.data.summary;
  const trades = state.data.trades || [];
  const sells = trades.filter((t) => t.side === "SELL");
  const wins = sells.filter((t) => Number(t.realized_pnl) > 0).length;

  // Provider-aware badge using backend metadata
  const pBadge = $("provider-badge");
  const provInfo = getProviderDisplay(state.data.provider);
  if (pBadge) {
    pBadge.textContent = provInfo.text;
    pBadge.title = provInfo.title;
    pBadge.className = `badge-provider ${provInfo.cls}`;
  }
  if ($("m-equity")) $("m-equity").textContent = fmtINR(s.total_equity);
  if ($("m-cash")) $("m-cash").textContent = fmtINR(s.cash);
  const u = $("m-unrealized");
  if (u) {
    u.textContent = fmtINR(s.unrealized_pnl, true);
    u.className = `value mono ${clsSign(s.unrealized_pnl)}`;
  }
  const r = $("m-realized");
  if (r) {
    r.textContent = fmtINR(s.realized_pnl, true);
    r.className = `value mono ${clsSign(s.realized_pnl)}`;
  }

  // Center performance hero strip
  $("p-equity").textContent = fmtINR(s.total_equity);
  const badge = $("p-overall-badge");
  badge.textContent = `${fmtINR(s.overall_pnl, true)} (${s.overall_pnl_pct >= 0 ? "+" : ""}${s.overall_pnl_pct.toFixed(2)}%)`;
  badge.className = `perf-badge mono ${clsSign(s.overall_pnl)}`;

  const eq = Number(s.total_equity) || 0;
  const invPct = eq > 0 ? Math.min(100, (Number(s.holdings_value) / eq) * 100) : 0;
  const cashPct = Math.max(0, 100 - invPct);
  $("alloc-invested-bar").style.width = `${invPct.toFixed(1)}%`;
  $("alloc-cash-bar").style.width = `${cashPct.toFixed(1)}%`;
  $("p-invested-pct").textContent = `${invPct.toFixed(1)}%`;
  $("p-cash-pct").textContent = `${cashPct.toFixed(1)}%`;

  $("p-invested").textContent = fmtINR(s.invested);
  $("p-holdings-val").textContent = `Worth ${fmtINR(s.holdings_value)}`;

  const pu = $("p-unrealized");
  pu.textContent = fmtINR(s.unrealized_pnl, true);
  pu.className = `perf-val mono ${clsSign(s.unrealized_pnl)}`;
  const unPct = Number(s.invested) > 0 ? (Number(s.unrealized_pnl) / Number(s.invested)) * 100 : 0;
  $("p-unrealized-pct").textContent = `${unPct >= 0 ? "+" : ""}${unPct.toFixed(2)}% on open`;

  const pr = $("p-realized");
  pr.textContent = fmtINR(s.realized_pnl, true);
  pr.className = `perf-val mono ${clsSign(s.realized_pnl)}`;
  $("p-closed-count").textContent = `${sells.length} closed sell${sells.length === 1 ? "" : "s"}`;

  $("p-charges").textContent = fmtINR(s.total_charges);
  const feePct = Number(s.invested) > 0 ? (Number(s.total_charges) / Number(s.invested)) * 100 : 0;
  $("p-charges-pct").textContent = `${feePct.toFixed(3)}% fee drag`;

  // Account tab stats
  $("a-start").textContent = fmtINR(s.starting_cash);
  $("a-invested").textContent = fmtINR(s.invested);
  $("a-value").textContent = fmtINR(s.holdings_value);
  $("a-charges").textContent = fmtINR(s.total_charges);
  const ret = $("a-return");
  ret.textContent = `${fmtINR(s.overall_pnl, true)} (${s.overall_pnl_pct >= 0 ? "+" : ""}${s.overall_pnl_pct.toFixed(2)}%)`;
  ret.className = `stat-val mono ${clsSign(s.overall_pnl)}`;
  $("a-winrate").textContent = sells.length ? `${Math.round((wins / sells.length) * 100)}% (${wins}/${sells.length})` : "No sells yet";

  // Allocation breakdown in Account tab
  const bdList = $("breakdown-list");
  if (bdList) {
    const rows = [
      ...state.data.holdings.map((h) => ({ label: h.symbol.split(":")[1] || h.symbol, value: h.current_value, cash: false })),
      { label: "Virtual Cash", value: s.cash, cash: true },
    ].sort((a, b) => b.value - a.value);
    bdList.innerHTML = rows
      .map((row) => {
        const pct = eq > 0 ? (row.value / eq) * 100 : 0;
        return `
          <div class="bd-row">
            <span class="mono"><b>${escapeHtml(row.label)}</b></span>
            <div class="bd-bar"><div class="bd-fill ${row.cash ? "cash" : ""}" style="width:${pct.toFixed(1)}%"></div></div>
            <span class="bd-val mono">${pct.toFixed(1)}% · ${fmtINR(row.value)}</span>
          </div>`;
      })
      .join("");
  }
  renderMarketStatus(state.data.market_status);
  renderSymbolBreakdown();
}

function renderWatchlist() {
  const list = $("watchlist-list");
  const wl = state.data.watchlist;
  $("wl-count").textContent = wl.length;
  list.innerHTML = "";
  wl.forEach((item) => {
    const [ex, ts] = item.symbol.split(":");
    const row = document.createElement("div");
    row.className = `wl-item ${item.symbol === state.activeSymbol ? "active" : ""}`;
    const priceText = item.ltp ? item.ltp.toLocaleString("en-IN", { minimumFractionDigits: 2 }) : "—";
    const chgText = `${pnlSignPrefix(item.change)}${item.change >= 0 ? "+" : ""}${item.change_pct.toFixed(2)}%`;
    row.innerHTML = `
      <button type="button" class="wl-select-btn" aria-pressed="${item.symbol === state.activeSymbol ? "true" : "false"}">
        <span class="wl-sym">${escapeHtml(ts || "")}</span>
        <span class="wl-ex">${escapeHtml(ex || "")}</span>
      </button>
      <div style="display:flex;align-items:center;gap:6px;">
        <div class="wl-right mono">
          <div class="wl-price">${escapeHtml(priceText)}</div>
          <div class="wl-chg ${clsSign(item.change)}">${escapeHtml(chgText)}</div>
        </div>
        <button type="button" class="wl-del" title="Remove ${escapeHtml(item.symbol)}" aria-label="Remove ${escapeHtml(item.symbol)} from watchlist">×</button>
      </div>
    `;
    row.querySelector(".wl-del").addEventListener("click", async (e) => {
      e.stopPropagation();
      await fetch("/api/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "remove", symbol: item.symbol }),
      });
      await fetchState();
    });
    row.querySelector(".wl-select-btn").addEventListener("click", () => selectSymbol(item.symbol));
    list.appendChild(row);
  });
}

function renderActiveHeader() {
  $("active-symbol").textContent = state.activeSymbol;
  $("ticket-symbol").textContent = state.activeSymbol;
  const q = getActiveQuote();
  if (!q) {
    $("active-ltp").textContent = "—";
    $("active-change").textContent = "—";
    return;
  }
  $("active-ltp").textContent = fmtINR(q.ltp);
  const chg = $("active-change");
  chg.textContent = `${q.change >= 0 ? "+" : ""}${q.change.toFixed(2)} (${q.change >= 0 ? "+" : ""}${q.change_pct.toFixed(2)}%)`;
  chg.className = `sym-change mono ${clsSign(q.change)}`;
  $("s-open").textContent = q.open.toFixed(2);
  $("s-high").textContent = q.high.toFixed(2);
  $("s-low").textContent = q.low.toFixed(2);
  $("s-close").textContent = q.prev_close.toFixed(2);
  $("s-lc").textContent = q.lower_circuit ? Number(q.lower_circuit).toFixed(2) : "—";
  $("s-uc").textContent = q.upper_circuit ? Number(q.upper_circuit).toFixed(2) : "—";
  const qFresh = getQuoteFreshness(q);
  const timeParts = [];
  if (q.last_trade_time) timeParts.push(`Last trade: ${q.last_trade_time}`);
  else if (qFresh.timestamp) timeParts.push(`As of: ${qFresh.timestamp}`);
  if (qFresh.status === "stale") timeParts.push(qFresh.label);
  else if (qFresh.status === "unavailable") timeParts.push("Quote unavailable");
  const timeEl = $("s-time");
  timeEl.textContent = timeParts.join(" · ");
  timeEl.className = qFresh.status === "stale" ? "quote-stale" : qFresh.status === "unavailable" ? "quote-unavail" : "muted";

  if ($("order-type").value === "MARKET") {
    $("order-price").value = q.ltp.toFixed(2);
  }
}

function bindSellButtons(root) {
  if (!root) return;
  root.querySelectorAll("[data-sell]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectSymbol(btn.dataset.sell);
      setSide("SELL");
      $("order-qty").value = btn.dataset.qty;
      applyQtyValidation($("order-qty"), $("order-qty-error"), $("btn-submit"));
      scheduleEstimate();
      if (isMobileLayout()) setMobileView("trade");
    });
  });
}

function renderHoldings() {
  const holdings = state.data.holdings;
  const eq = Number(state.data.summary.total_equity) || 0;
  $("h-count").textContent = holdings.length;
  const tbody = $("holdings-tbody");
  const cards = $("holdings-cards");
  const tableWrap = tbody ? tbody.closest(".table-scroll") : null;
  const mobile = isMobileLayout();

  if (mobile && cards) {
    if (tableWrap) tableWrap.classList.add("hidden");
    cards.classList.remove("hidden");
    if (!holdings.length) {
      cards.innerHTML = `<div class="muted mobile-empty">No open paper holdings yet. Place a simulated BUY from Trade.</div>`;
      return;
    }
    const s = state.data.summary;
    const totCls = clsSign(s.unrealized_pnl);
    const totPct = Number(s.invested) > 0 ? (Number(s.unrealized_pnl) / Number(s.invested)) * 100 : 0;
    cards.innerHTML =
      holdings
        .map((h) => {
          const wt = eq > 0 ? (Number(h.current_value) / eq) * 100 : 0;
          const cls = clsSign(h.pnl);
          const symEsc = escapeHtml(h.symbol);
          const nameEsc = h.name ? `<div class="mc-sub muted">${escapeHtml(h.name)}</div>` : "";
          return `
          <article class="m-card">
            <div class="mc-top">
              <div>
                <div class="mc-sym">${symEsc}</div>
                ${nameEsc}
              </div>
              <div class="mc-pnl">
                <span class="pnl-pill ${cls}">${pnlSignPrefix(h.pnl)}${fmtINR(h.pnl, true)} (${h.pnl_pct >= 0 ? "+" : ""}${Number(h.pnl_pct).toFixed(2)}%)</span>
              </div>
            </div>
            <div class="mc-grid mono">
              <div><span class="mc-k">Qty</span><span class="mc-v">${escapeHtml(h.qty)}</span></div>
              <div><span class="mc-k">Avg</span><span class="mc-v">₹${Number(h.avg_price).toFixed(2)}</span></div>
              <div><span class="mc-k">LTP</span><span class="mc-v">₹${Number(h.ltp).toFixed(2)}</span></div>
              <div><span class="mc-k">Value</span><span class="mc-v">${fmtINR(h.current_value)}</span></div>
            </div>
            <div class="mc-foot">
              <span class="muted mono">Weight ${wt.toFixed(1)}% · Cost ${fmtINR(h.invested)}</span>
              <button type="button" class="btn-mini" data-sell="${symEsc}" data-qty="${escapeHtml(h.qty)}">Sell</button>
            </div>
          </article>`;
        })
        .join("") +
      `<div class="m-card m-card-total">
        <span class="mc-k">Total Open Holdings</span>
        <span class="pnl-pill ${totCls}">${pnlSignPrefix(s.unrealized_pnl)}${fmtINR(s.unrealized_pnl, true)} (${totPct >= 0 ? "+" : ""}${totPct.toFixed(2)}%)</span>
      </div>`;
    bindSellButtons(cards);
    return;
  }

  if (cards) cards.classList.add("hidden");
  if (tableWrap) tableWrap.classList.remove("hidden");
  if (!holdings.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted" style="padding:16px;text-align:center;">No open paper holdings yet. Place a simulated BUY on the right.</td></tr>`;
    return;
  }
  const rowsHtml = holdings
    .map((h) => {
      const wt = eq > 0 ? (Number(h.current_value) / eq) * 100 : 0;
      const cls = clsSign(h.pnl);
      const symEsc = escapeHtml(h.symbol);
      return `
      <tr>
        <td><b>${symEsc}</b></td>
        <td>
          <div class="weight-cell mono">
            <div class="weight-bar"><div class="weight-fill" style="width:${Math.min(100, wt).toFixed(1)}%"></div></div>
            <span class="muted">${wt.toFixed(1)}%</span>
          </div>
        </td>
        <td class="num">${escapeHtml(h.qty)}</td>
        <td class="num">${Number(h.avg_price).toFixed(2)}</td>
        <td class="num">${Number(h.ltp).toFixed(2)}</td>
        <td class="num">${fmtINR(h.invested)}</td>
        <td class="num">${fmtINR(h.current_value)}</td>
        <td class="num"><span class="pnl-pill ${cls}">${pnlSignPrefix(h.pnl)}${fmtINR(h.pnl, true)} (${h.pnl_pct >= 0 ? "+" : ""}${Number(h.pnl_pct).toFixed(2)}%)</span></td>
        <td class="num"><button type="button" class="btn-mini" data-sell="${symEsc}" data-qty="${escapeHtml(h.qty)}">Sell</button></td>
      </tr>`;
    })
    .join("");
  const s = state.data.summary;
  const totCls = clsSign(s.unrealized_pnl);
  const totPct = Number(s.invested) > 0 ? (Number(s.unrealized_pnl) / Number(s.invested)) * 100 : 0;
  tbody.innerHTML =
    rowsHtml +
    `<tr style="background:var(--panel-2);font-weight:700;">
      <td colspan="5">Total Open Holdings</td>
      <td class="num">${fmtINR(s.invested)}</td>
      <td class="num">${fmtINR(s.holdings_value)}</td>
      <td class="num"><span class="pnl-pill ${totCls}">${pnlSignPrefix(s.unrealized_pnl)}${fmtINR(s.unrealized_pnl, true)} (${totPct >= 0 ? "+" : ""}${totPct.toFixed(2)}%)</span></td>
      <td></td>
    </tr>`;
  bindSellButtons(tbody);
}

function renderHistory() {
  const allTrades = state.data.trades || [];
  $("t-count").textContent = allTrades.length;

  const filterSel = $("history-tag-filter");
  if (filterSel) {
    const tags = (state.data && state.data.tags) || [];
    const current = state.tagFilter || "";
    filterSel.innerHTML =
      `<option value="">All tags</option>` +
      tags.map((tg) => `<option value="${escapeHtml(tg)}"${tg === current ? " selected" : ""}>${escapeHtml(tg)}</option>`).join("");
  }

  const symSel = $("history-symbol-filter");
  if (symSel) {
    const syms = [...new Set(allTrades.map((t) => t.symbol).filter(Boolean))].sort();
    const curSym = state.historyFilters.symbol || "";
    symSel.innerHTML =
      `<option value="">All symbols</option>` +
      syms.map((s) => `<option value="${escapeHtml(s)}"${s === curSym ? " selected" : ""}>${escapeHtml(s)}</option>`).join("");
  }

  const hf = state.historyFilters;
  const q = (hf.search || "").trim().toLowerCase();
  const hasFilter = Boolean(state.tagFilter || q || hf.symbol || hf.side || hf.entry || hf.from || hf.to);

  const trades = allTrades.filter((t) => {
    if (state.tagFilter && t.tag !== state.tagFilter) return false;
    if (hf.symbol && t.symbol !== hf.symbol) return false;
    if (hf.side && t.side !== hf.side) return false;
    if (hf.entry === "backdated" && !t.backdated) return false;
    if (hf.entry === "regular" && t.backdated) return false;
    const tradeDay = String(t.timestamp || "").slice(0, 10);
    if (hf.from && tradeDay < hf.from) return false;
    if (hf.to && tradeDay > hf.to) return false;
    if (q) {
      const hay = `${t.symbol || ""} ${t.tag || ""} ${t.note || ""} ${t.side || ""} ${tradeDay}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const clearBtn = $("history-clear-filters");
  if (clearBtn) clearBtn.classList.toggle("hidden", !hasFilter);
  const matchCount = $("history-match-count");
  if (matchCount) {
    matchCount.textContent = hasFilter ? `Showing ${trades.length} of ${allTrades.length}` : "";
  }

  const tbody = $("history-tbody");
  const cards = $("history-cards");
  const tableWrap = tbody ? tbody.closest(".table-scroll") : null;
  const mobile = isMobileLayout();

  if (mobile && cards) {
    if (tableWrap) tableWrap.classList.add("hidden");
    cards.classList.remove("hidden");
    if (!trades.length) {
      cards.innerHTML = `<div class="muted mobile-empty">${hasFilter ? "No trades match the selected filters." : "No simulated trades yet."}</div>`;
      return;
    }
    cards.innerHTML = trades
      .map((t) => {
        const sideCls = t.side === "BUY" ? "pos" : "neg";
        const realHtml = t.side === "SELL"
          ? `<span class="${clsSign(t.realized_pnl)}">${pnlSignPrefix(t.realized_pnl)}${fmtINR(t.realized_pnl, true)}</span>`
          : "—";
        const tsEsc = escapeHtml(String(t.timestamp || "").replace("T", " ").slice(0, 16));
        const bdHtml = t.backdated ? ` <span class="tag-chip">BD</span>` : "";
        const tagHtml = t.tag ? `<span class="tag-chip">${escapeHtml(t.tag)}</span>` : "";
        return `
        <article class="m-card">
          <div class="mc-top">
            <div>
              <div class="mc-sym">${escapeHtml(t.symbol)} <span class="${sideCls} mc-side">${escapeHtml(t.side)}</span>${bdHtml}</div>
              <div class="mc-sub muted mono">${tsEsc}</div>
            </div>
            ${tagHtml}
          </div>
          <div class="mc-grid mono">
            <div><span class="mc-k">Qty</span><span class="mc-v">${escapeHtml(t.qty)}</span></div>
            <div><span class="mc-k">Price</span><span class="mc-v">₹${Number(t.price).toFixed(2)}</span></div>
            <div><span class="mc-k">Charges</span><span class="mc-v">₹${Number(t.charges).toFixed(2)}</span></div>
            <div><span class="mc-k">Realized</span><span class="mc-v">${realHtml}</span></div>
          </div>
          ${t.note ? `<div class="mc-note muted">${escapeHtml(t.note)}</div>` : ""}
        </article>`;
      })
      .join("");
    return;
  }

  if (cards) cards.classList.add("hidden");
  if (tableWrap) tableWrap.classList.remove("hidden");
  if (!trades.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted" style="padding:16px;text-align:center;">${hasFilter ? "No trades match the selected filters." : "No simulated trades yet."}</td></tr>`;
    return;
  }
  tbody.innerHTML = trades
    .map((t) => {
      const sideCls = t.side === "BUY" ? "pos" : "neg";
      const real = t.side === "SELL" ? `<span class="${clsSign(t.realized_pnl)}">${fmtINR(t.realized_pnl, true)}</span>` : "—";
      const tagHtml = t.tag ? `<span class="tag-chip">${escapeHtml(t.tag)}</span>` : "—";
      const bdHtml = t.backdated ? ` <span class="tag-chip" title="Backdated investment">BD</span>` : "";
      return `
        <tr>
          <td class="muted">${escapeHtml(t.id)}</td>
          <td class="mono muted">${escapeHtml(String(t.timestamp || "").replace("T", " ").slice(0, 19))}${bdHtml}</td>
          <td class="${sideCls}"><b>${escapeHtml(t.side)}</b></td>
          <td>${escapeHtml(t.symbol)}</td>
          <td class="num">${escapeHtml(t.qty)}</td>
          <td class="num">${Number(t.price).toFixed(2)}</td>
          <td class="num">${Number(t.charges).toFixed(2)}</td>
          <td class="num">${real}</td>
          <td>${tagHtml}</td>
          <td class="muted">${escapeHtml(t.note || "")}</td>
        </tr>`;
    })
    .join("");
}

function updateTicketStatic() {
  const btn = $("btn-submit");
  const otype = $("order-type").value;
  const prefix = otype === "LIMIT" || otype === "SL" ? `Queue ${otype} ` : "Paper ";
  btn.textContent = `${prefix}${state.side} ${state.activeSymbol}`;
  btn.className = `btn-submit ${state.side === "BUY" ? "buy" : "sell"}`;
  $("est-total-label").textContent = state.side === "BUY" ? "Total Debit" : "Net Proceeds";
  const pLabel = $("order-price-label");
  if (pLabel) {
    pLabel.textContent = otype === "SL" ? "Trigger ₹" : otype === "LIMIT" ? "Limit ₹" : "Price (₹)";
  }
  const dateInput = $("order-date");
  if (dateInput) {
    if (!dateInput.max) {
      const now = new Date();
      const ist = new Date(now.getTime() + (5.5 * 60 + now.getTimezoneOffset()) * 60000);
      dateInput.max = ist.toISOString().slice(0, 10);
    }
    const isPending = otype === "LIMIT" || otype === "SL";
    dateInput.disabled = isPending;
    if (isPending && dateInput.value) {
      dateInput.value = "";
      const dh = $("order-date-hint");
      if (dh) { dh.textContent = ""; dh.classList.add("hidden"); }
    }
  }
  const rRow = $("est-realized-row");
  if (rRow) rRow.classList.toggle("hidden", state.side !== "SELL");
  if (state.data) {
    $("est-cash").textContent = fmtINR(state.data.summary.cash);
    $("est-owned").textContent = getOwnedQty(state.activeSymbol);
  }
}

function scheduleEstimate() {
  clearTimeout(state.estTimer);
  state.estTimer = setTimeout(fetchEstimate, 180);
}

function renderCoachItems(items) {
  if (!Array.isArray(items) || !items.length) {
    return `<div class="muted" style="font-size:11.5px;padding:6px 0;">None right now.</div>`;
  }
  return items
    .map((c) => {
      const sev = escapeHtml(c.severity || "info");
      const whyHtml = c.why
        ? `<details class="coach-item-why"><summary>Why?</summary><div>${escapeHtml(c.why)}</div></details>`
        : "";
      return `
        <div class="coach-item sev-${sev}">
          <div class="coach-item-head">
            <span class="coach-dot" aria-hidden="true"></span>
            <span class="coach-item-title">${escapeHtml(c.title || "")}</span>
          </div>
          ${c.detail ? `<div class="coach-item-detail">${escapeHtml(c.detail)}</div>` : ""}
          ${whyHtml}
        </div>`;
    })
    .join("");
}

async function fetchCoachCheck(qty, price) {
  const box = $("coach-check-box");
  if (!box) return;
  const cfg = state.data?.coach_config;
  if (cfg && cfg.enabled === false) {
    box.classList.add("hidden");
    return;
  }
  if (!qty || qty <= 0 || !price || price <= 0) {
    box.classList.add("hidden");
    return;
  }
  const seq = ++state.coachCheckSeq;
  try {
    const res = await fetch("/api/coach/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        symbol: state.activeSymbol,
        side: state.side,
        order_type: $("order-type").value,
        qty,
        price,
        tag: ($("order-tag")?.value || "").trim(),
        note: ($("order-note")?.value || "").trim(),
      }),
    });
    const data = await res.json();
    if (seq !== state.coachCheckSeq) return;
    if (!res.ok || data.enabled === false) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    const sc = $("cc-score");
    if (sc) sc.textContent = `Check ${data.score}/100`;
    const list = $("cc-list");
    if (list) list.innerHTML = renderCoachItems(data.checks || []);
    const soc = $("cc-socratic");
    if (soc) {
      if (data.socratic_prompt) {
        soc.textContent = `Reflect: ${data.socratic_prompt}`;
        soc.classList.remove("hidden");
      } else {
        soc.classList.add("hidden");
      }
    }
  } catch {
    // Non-blocking helper
  }
}

async function fetchChartExplain() {
  const pane = $("tab-explain");
  if (!pane) return;
  if ($("ce-takeaway")) $("ce-takeaway").textContent = "Analyzing candles…";
  const aiKey = `${state.activeSymbol}|${state.interval}`;
  if (state.explainAiKey !== aiKey) {
    state.explainAiKey = aiKey;
    const aiBox = $("ce-ai-box");
    const aiBody = $("ce-ai-body");
    const aiModel = $("ce-ai-model");
    if (aiBox) aiBox.classList.add("hidden");
    if (aiBody) aiBody.innerHTML = "";
    if (aiModel) aiModel.textContent = "";
    if ($("btn-explain-ai")) {
      $("btn-explain-ai").disabled = false;
      $("btn-explain-ai").textContent = "AI Analysis";
    }
  }
  if ($("ce-metrics")) $("ce-metrics").classList.add("hidden");
  if ($("ce-range-wrap")) $("ce-range-wrap").classList.add("hidden");
  try {
    const res = await fetch(
      `/api/coach/explain?symbol=${encodeURIComponent(state.activeSymbol)}&interval=${encodeURIComponent(state.interval)}`
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not explain chart");

    const trendText = data.trend || "—";
    const trendEl = $("ce-trend");
    if (trendEl) {
      trendEl.textContent = trendText;
      const tLow = trendText.toLowerCase();
      let tCls = "neutral";
      if (tLow.includes("uptrend") || tLow.includes("above sma") || tLow.includes("recovering")) tCls = "bull";
      else if (tLow.includes("downtrend") || tLow.includes("below sma") || tLow.includes("cooling")) tCls = "bear";
      trendEl.className = `ce-trend-pill ${tCls}`;
    }
    const metaEl = $("ce-meta");
    if (metaEl) metaEl.textContent = `${data.symbol || state.activeSymbol} · ${data.interval || state.interval}`;
    if ($("ce-takeaway")) $("ce-takeaway").textContent = data.takeaway || "";

    const m = data.metrics || {};
    const metricsEl = $("ce-metrics");
    if (metricsEl && (m.sma20 != null || m.rsi != null || m.vol_ratio != null)) {
      const tiles = [];
      if (m.sma20 != null && m.last_close != null) {
        const diffPct = ((m.last_close - m.sma20) / m.sma20) * 100;
        const signCls = diffPct >= 0 ? "pos" : "neg";
        tiles.push(`
          <div class="ce-metric">
            <span class="ce-m-label">SMA 20</span>
            <span class="ce-m-val mono">${fmtINR(m.sma20)}</span>
            <span class="ce-m-sub mono ${signCls}">${diffPct >= 0 ? "+" : ""}${diffPct.toFixed(1)}% vs LTP</span>
          </div>`);
      }
      if (m.sma50 != null) {
        const bull = m.sma20 != null && m.sma20 > m.sma50;
        tiles.push(`
          <div class="ce-metric">
            <span class="ce-m-label">SMA 50</span>
            <span class="ce-m-val mono">${fmtINR(m.sma50)}</span>
            <span class="ce-m-sub ${bull ? "pos" : "neg"}">${m.sma20 != null ? (bull ? "Bullish stack" : "Bearish stack") : "Baseline"}</span>
          </div>`);
      }
      if (m.rsi != null) {
        let rZone = "Neutral";
        let rCls = "";
        if (m.rsi >= 70) { rZone = "Overbought"; rCls = "warn"; }
        else if (m.rsi <= 30) { rZone = "Oversold"; rCls = "pos"; }
        tiles.push(`
          <div class="ce-metric">
            <span class="ce-m-label">RSI (14)</span>
            <span class="ce-m-val mono ${rCls}">${Number(m.rsi).toFixed(1)}</span>
            <span class="ce-m-sub ${rCls}">${rZone}</span>
          </div>`);
      }
      if (m.vol_ratio != null) {
        const vLbl = m.vol_ratio >= 1.5 ? "High" : m.vol_ratio <= 0.6 ? "Light" : "Normal";
        tiles.push(`
          <div class="ce-metric">
            <span class="ce-m-label">Volume</span>
            <span class="ce-m-val mono">${Number(m.vol_ratio).toFixed(2)}×</span>
            <span class="ce-m-sub">${vLbl} vs 20-bar avg</span>
          </div>`);
      }
      metricsEl.innerHTML = tiles.join("");
      metricsEl.classList.toggle("hidden", tiles.length === 0);
    }

    const rangeWrap = $("ce-range-wrap");
    if (rangeWrap && m.support != null && m.resistance != null && m.resistance > m.support && m.last_close != null) {
      const pct = Math.max(0, Math.min(100, ((m.last_close - m.support) / (m.resistance - m.support)) * 100));
      if ($("ce-sup")) $("ce-sup").textContent = fmtINR(m.support);
      if ($("ce-res")) $("ce-res").textContent = fmtINR(m.resistance);
      if ($("ce-range-fill")) $("ce-range-fill").style.width = `${pct.toFixed(1)}%`;
      if ($("ce-range-marker")) $("ce-range-marker").style.left = `${pct.toFixed(1)}%`;
      rangeWrap.classList.remove("hidden");
    }

    if ($("ce-bullets")) $("ce-bullets").innerHTML = renderCoachItems(data.bullets || []);
  } catch (err) {
    if ($("ce-takeaway")) $("ce-takeaway").textContent = err.message || "Chart analysis unavailable.";
  }
}

async function fetchPortfolioDebrief() {
  const box = $("coach-debrief-box");
  if (!box) return;
  try {
    const res = await fetch("/api/coach/debrief");
    const data = await res.json();
    if (!res.ok) return;
    if ($("cd-headline")) $("cd-headline").textContent = data.headline || "Portfolio check";
    const gr = $("cd-grade");
    if (gr) {
      gr.textContent = `${data.grade} · ${data.score}/100`;
      gr.className = `coach-grade mono ${data.score >= 80 ? "" : data.score >= 65 ? "warn" : "risk"}`;
    }
    if ($("cd-highlights")) $("cd-highlights").innerHTML = renderCoachItems(data.highlights || []);
    if ($("cd-watchouts")) $("cd-watchouts").innerHTML = renderCoachItems(data.watchouts || []);
  } catch {
    // Non-blocking
  }
}

async function fetchEstimate() {
  const qtyRes = applyQtyValidation($("order-qty"), $("order-qty-error"), $("btn-submit"));
  const qty = qtyRes.valid ? qtyRes.qty : 0;
  const price = Number($("order-price").value || "0");
  const rEl = $("est-realized");
  if (!qtyRes.valid || !Number.isFinite(price) || price <= 0) {
    $("est-gross").textContent = "₹0.00";
    $("est-charges").textContent = "₹0.00";
    $("est-total").textContent = "₹0.00";
    if (rEl) rEl.textContent = "—";
    return;
  }
  const reqSeq = ++state.estReqSeq;
  const gross = qty * price;
  $("est-gross").textContent = fmtINR(gross);
  try {
    const res = await fetch("/api/charges", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: state.activeSymbol, side: state.side, qty, price }),
    });
    const data = await res.json();
    if (reqSeq !== state.estReqSeq) return;
    const ch = Number(data?.charges?.total || 0);
    $("est-charges").textContent = fmtINR(ch);
    const total = state.side === "BUY" ? gross + ch : gross - ch;
    $("est-total").textContent = fmtINR(total);
    if (state.side === "SELL" && rEl && state.data) {
      const h = (state.data.holdings || []).find((x) => x.symbol === state.activeSymbol);
      if (h) {
        const netReal = gross - h.avg_price * qty - ch;
        rEl.textContent = fmtINR(netReal, true);
        rEl.className = clsSign(netReal);
      } else {
        rEl.textContent = "—";
        rEl.className = "";
      }
    }
  } catch {
    $("est-charges").textContent = "—";
  }
  fetchCoachCheck(qty, price);
}

function showToast(msg, ok = true) {
  const el = $("ticket-toast");
  el.textContent = msg;
  el.className = `toast ${ok ? "ok" : "err"}`;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 4500);
}

function setSide(side) {
  state.side = side;
  $("side-buy").classList.toggle("active", side === "BUY");
  $("side-sell").classList.toggle("active", side === "SELL");
  updateTicketStatic();
  scheduleEstimate();
}

async function selectSymbol(sym) {
  state.activeSymbol = sym;
  renderWatchlist();
  renderActiveHeader();
  updateTicketStatic();
  scheduleEstimate();
  if (isMobileLayout() && document.body.getAttribute("data-mobile-view") === "watchlist") {
    setMobileView("chart");
  }
  await loadCandles();
}

let kiteBannerDismissed = false;

function renderKiteBanner(kiteStatus) {
  const banner = $("kite-auth-banner");
  if (!banner) return;
  if (!kiteStatus || kiteStatus.ok) {
    kiteBannerDismissed = false;
    banner.classList.add("hidden");
    return;
  }
  if (kiteBannerDismissed) return;
  const titleEl = $("kb-title");
  const msgEl = $("kb-msg");
  const copyBtn = $("kb-copy");
  if (kiteStatus.auth_expired) {
    const cmd = kiteStatus.reauth_cmd || "kite auth login";
    titleEl.textContent = "Provider session expired";
    msgEl.innerHTML = `Market quotes are paused. Run <code>${escapeHtml(cmd)}</code> in your terminal, then retry.`;
    copyBtn.classList.remove("hidden");
  } else {
    titleEl.textContent = "Market data unavailable";
    msgEl.textContent = kiteStatus.message || "Could not fetch quotes from the configured market-data provider.";
    copyBtn.classList.add("hidden");
  }
  banner.classList.remove("hidden");
}

async function fetchState() {
  const reqSeq = ++state.stateReqSeq;
  const res = await fetch("/api/state");
  const data = await res.json();
  if (reqSeq !== state.stateReqSeq) return;
  if (!res.ok) throw new Error(data.error || "Failed to load state");
  state.data = data;
  renderKiteBanner(data.kite_status);
  if (!data.watchlist.some((w) => w.symbol === state.activeSymbol) && data.watchlist.length) {
    state.activeSymbol = data.watchlist[0].symbol;
  }
  renderTopMetrics();
  renderWatchlist();
  renderActiveHeader();
  renderHoldings();
  renderPendingOrders();
  renderHistory();
  renderTradeMarkers();
  updateTicketStatic();
  scheduleEstimate();
  if (Array.isArray(data.just_filled) && data.just_filled.length) {
    const f = data.just_filled[0];
    showToast(`Auto-filled ${f.side} ${f.qty} x ${f.symbol} @ ${fmtINR(f.price)}`, true);
  }
  const acctPane = $("tab-account");
  if (acctPane && !acctPane.classList.contains("hidden")) {
    fetchBenchmark();
    fetchPortfolioDebrief();
  }
}

// Event bindings
$("side-buy").addEventListener("click", () => setSide("BUY"));
$("side-sell").addEventListener("click", () => setSide("SELL"));

const quickBuy = $("quick-buy");
const quickSell = $("quick-sell");
if (quickBuy) quickBuy.addEventListener("click", () => { setSide("BUY"); setMobileView("trade"); });
if (quickSell) quickSell.addEventListener("click", () => { setSide("SELL"); setMobileView("trade"); });

document.querySelectorAll(".mnav-btn").forEach((btn) => {
  btn.addEventListener("click", () => setMobileView(btn.dataset.view));
});

$("order-type").addEventListener("change", (e) => {
  const hasBackdate = Boolean($("order-date")?.value);
  const needsPrice = e.target.value !== "MARKET" || hasBackdate;
  $("order-price").disabled = !needsPrice;
  const q = getActiveQuote();
  if (!needsPrice && q) $("order-price").value = q.ltp.toFixed(2);
  updateTicketStatic();
  scheduleEstimate();
});
$("order-qty").addEventListener("input", () => {
  applyQtyValidation($("order-qty"), $("order-qty-error"), $("btn-submit"));
  scheduleEstimate();
});
$("order-price").addEventListener("input", scheduleEstimate);
const orderDateInput = $("order-date");
if (orderDateInput) {
  orderDateInput.addEventListener("change", async () => {
    const val = orderDateInput.value.trim();
    const hint = $("order-date-hint");
    const otype = $("order-type").value;
    if (!val) {
      const needsPrice = otype !== "MARKET";
      $("order-price").disabled = !needsPrice;
      const q = getActiveQuote();
      if (!needsPrice && q) $("order-price").value = q.ltp.toFixed(2);
      if (hint) { hint.textContent = ""; hint.classList.add("hidden"); }
      scheduleEstimate();
      return;
    }
    $("order-price").disabled = false;
    if (hint) {
      hint.textContent = "Looking up historical close…";
      hint.classList.remove("hidden");
    }
    try {
      const res = await fetch(
        `/api/historical-price?symbol=${encodeURIComponent(state.activeSymbol)}&date=${encodeURIComponent(val)}`
      );
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Historical price unavailable");
      $("order-price").value = Number(data.close).toFixed(2);
      if (hint) {
        const note = data.exact_match
          ? `Close on ${data.candle_date}: ${fmtINR(data.close)}`
          : `Holiday/weekend — prior close (${data.candle_date}): ${fmtINR(data.close)}`;
        hint.textContent = `${note} · editable`;
      }
      scheduleEstimate();
    } catch (err) {
      if (hint) {
        hint.textContent = err.message || "Enter price manually for this date.";
      }
    }
  });
}
if ($("order-tag")) $("order-tag").addEventListener("input", scheduleEstimate);
if ($("order-note")) $("order-note").addEventListener("input", scheduleEstimate);

function closeExplainModal() {
  state.coachExplainOpen = false;
  if ($("btn-explain-chart")) $("btn-explain-chart").classList.remove("active");
}

function activateBottomTab(tabName) {
  const targetTab = document.querySelector(`.tab[data-tab="${tabName}"]`);
  const targetBody = $(`tab-${tabName}`);
  if (!targetTab || !targetBody) return;
  document.querySelectorAll(".tab").forEach((t) => {
    const active = t === targetTab;
    t.classList.toggle("active", active);
    t.setAttribute("aria-selected", active ? "true" : "false");
    t.setAttribute("tabindex", active ? "0" : "-1");
  });
  document.querySelectorAll(".tab-body").forEach((b) => b.classList.add("hidden"));
  targetBody.classList.remove("hidden");

  const isExplain = tabName === "explain";
  state.coachExplainOpen = isExplain;
  if ($("btn-explain-chart")) $("btn-explain-chart").classList.toggle("active", isExplain);

  if (isExplain) {
    fetchChartExplain();
  } else if (tabName === "account") {
    fetchBenchmark();
    fetchPortfolioDebrief();
    requestAnimationFrame(() => {
      const el = $("equity-chart-container");
      if (state.equityChart && el && el.clientWidth > 0) {
        state.equityChart.applyOptions({ width: el.clientWidth });
        state.equityChart.timeScale().fitContent();
      }
    });
  }
}

const btnExplainChart = $("btn-explain-chart");
if (btnExplainChart) {
  btnExplainChart.addEventListener("click", () => {
    activateBottomTab("explain");
    const panel = document.querySelector(".bottom-panel");
    if (panel && window.innerWidth <= 1024) {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  });
}
const btnExplainClose = $("btn-explain-close");
if (btnExplainClose) {
  btnExplainClose.addEventListener("click", () => activateBottomTab("holdings"));
}
async function runExplainAiAnalysis() {
  const btn = $("btn-explain-ai");
  const aiBox = $("ce-ai-box");
  const aiBody = $("ce-ai-body");
  const aiModel = $("ce-ai-model");
  if (!aiBox || !aiBody) return;

  const reqKey = `${state.activeSymbol}|${state.interval}`;
  state.explainAiKey = reqKey;
  aiBox.classList.remove("hidden", "error");
  aiBody.innerHTML = `<span class="muted">Analyzing ${escapeHtml(state.activeSymbol)} (${escapeHtml(state.interval)}) with AI…</span>`;
  if (aiModel) aiModel.textContent = "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Analyzing…";
  }

  const prompt = (
    `Give a concise, practical deeper analysis of ${state.activeSymbol} on the ${state.interval} chart. ` +
    `Cover: (1) current setup & trend structure, (2) key support/resistance and risk levels, ` +
    `(3) volume & momentum context, and (4) **Suggested Next Action** — give one clear, educational paper-trading action ` +
    `(e.g., wait for a pullback/breakout, place a LIMIT entry near support, trim/hold if already held, or set a Stop-Loss) ` +
    `with concrete price level(s) to watch and a brief risk note. ` +
    `Include a fenced \`paper-action\` JSON block if you are suggesting a concrete order. ` +
    `Keep it crisp and structured with short bullet points.`
  );

  let fullText = "";
  let gotError = false;
  try {
    const res = await fetch("/api/coach/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        messages: [{ role: "user", content: prompt }],
        symbol: state.activeSymbol,
        interval: state.interval,
        include_context: true,
      }),
    });
    if (!res.ok || !res.body) {
      let errMsg = "AI Analysis failed. Check your LLM provider in Coach settings.";
      try {
        const d = await res.json();
        if (d.error) errMsg = d.error;
      } catch {}
      throw new Error(errMsg);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (state.explainAiKey !== reqKey) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        let ev = null;
        try {
          ev = JSON.parse(line.slice(5).trim());
        } catch {
          continue;
        }
        if ((ev.type === "meta" || ev.type === "done") && ev.model && aiModel) {
          aiModel.textContent = ev.model;
        } else if (ev.type === "delta" && ev.text) {
          fullText += ev.text;
          aiBody.innerHTML = renderCoachRichHtml(fullText);
        } else if (ev.type === "error") {
          gotError = true;
          aiBox.classList.add("error");
          aiBody.innerHTML = `<span>${escapeHtml(ev.error || "Streaming error")}</span>`;
        }
      }
    }
    if (!fullText && !gotError && state.explainAiKey === reqKey) {
      aiBox.classList.add("error");
      aiBody.innerHTML = `<span>Empty response from model.</span>`;
    }
  } catch (err) {
    if (state.explainAiKey === reqKey) {
      aiBox.classList.add("error");
      aiBody.innerHTML = `<span>${escapeHtml(err.message || "AI analysis unavailable.")}</span>`;
    }
  } finally {
    if (btn && state.explainAiKey === reqKey) {
      btn.disabled = false;
      btn.textContent = fullText ? "Refresh AI" : "AI Analysis";
    }
  }
}

const btnExplainAi = $("btn-explain-ai");
if (btnExplainAi) {
  btnExplainAi.addEventListener("click", runExplainAiAnalysis);
}
const btnExplainAiSettings = $("btn-explain-ai-settings");
if (btnExplainAiSettings) {
  btnExplainAiSettings.addEventListener("click", () => openSettingsModal("coach"));
}
const btnExplainAsk = $("btn-explain-ask");
if (btnExplainAsk) {
  btnExplainAsk.addEventListener("click", () => {
    if (typeof openCoachDrawer === "function") {
      openCoachDrawer();
      const inp = $("cdw-input");
      if (inp) {
        inp.value = `Explain the current ${state.activeSymbol} (${state.interval}) chart setup, key support/resistance, and what to watch next.`;
        inp.focus();
      }
    }
  });
}
const ccTuneBtn = $("cc-tune-btn");
if (ccTuneBtn) {
  ccTuneBtn.addEventListener("click", () => openSettingsModal("coach"));
}
const ccAskBtn = $("cc-ask-btn");
if (ccAskBtn) {
  ccAskBtn.addEventListener("click", () => openCoachDrawer());
}
const pmCoachChat = $("pm-coach-chat");
if (pmCoachChat) {
  pmCoachChat.addEventListener("click", () => {
    closeProfileMenu();
    openCoachDrawer();
  });
}

function updateCoachModelLabel() {
  const lbl = $("cdw-model-label");
  if (!lbl) return;
  const cfg = state.data?.coach_config;
  lbl.textContent = cfg ? `${cfg.llm_provider} · ${cfg.llm_model}` : "openrouter · deepseek/deepseek-chat";
}

let _coachLastFocused = null;
function openCoachDrawer() {
  _coachLastFocused = document.activeElement;
  updateCoachModelLabel();
  $("coach-drawer")?.classList.remove("hidden");
  $("coach-drawer-backdrop")?.classList.remove("hidden");
  setTimeout(() => $("cdw-input")?.focus(), 80);
}

function closeCoachDrawer() {
  $("coach-drawer")?.classList.add("hidden");
  $("coach-drawer-backdrop")?.classList.add("hidden");
  if (_coachLastFocused && typeof _coachLastFocused.focus === "function") {
    try { _coachLastFocused.focus(); } catch {}
    _coachLastFocused = null;
  }
}

function renderMarkdownSafe(text) {
  const raw = String(text || "");
  if (window.marked && window.DOMPurify) {
    try {
      const html = window.marked.parse(raw, { breaks: true, gfm: true });
      return window.DOMPurify.sanitize(html);
    } catch {}
  }
  return escapeHtml(raw).replace(/\n/g, "<br>");
}

function normalizePaperAction(obj) {
  if (!obj || typeof obj !== "object") return null;
  const side = String(obj.side || "").toUpperCase();
  if (side !== "BUY" && side !== "SELL") return null;
  const rawSym = String(obj.symbol || state.activeSymbol || "").trim().toUpperCase();
  if (!rawSym) return null;
  const symbol = rawSym.includes(":") ? rawSym : `NSE:${rawSym}`;
  const rawType = String(obj.order_type || "LIMIT").toUpperCase();
  const order_type = ["MARKET", "LIMIT", "SL", "LIMIT_SIM"].includes(rawType) ? rawType : "LIMIT";
  const qtyRes = validateOrderQty(obj.qty);
  if (!qtyRes.valid) return null;
  const qty = qtyRes.qty;
  const priceNum = obj.price != null && obj.price !== "" ? Number(obj.price) : null;
  const price = priceNum && Number.isFinite(priceNum) && priceNum > 0 ? Number(priceNum.toFixed(2)) : null;
  return {
    symbol,
    side,
    order_type,
    qty,
    price,
    tag: String(obj.tag || "coach").trim().slice(0, 24),
    note: String(obj.note || obj.reason || "Coach suggested paper trade").trim().slice(0, 140),
    reason: String(obj.reason || "").trim().slice(0, 220),
  };
}

function renderPaperActionCard(action) {
  const payloadAttr = escapeHtml(JSON.stringify(action));
  const sideCls = action.side === "BUY" ? "pos" : "neg";
  const pxText = action.price != null ? ` @ ${fmtINR(action.price)}` : " @ Market LTP";
  const actionLabel = action.order_type === "LIMIT" || action.order_type === "SL"
    ? `Queue ${action.order_type}`
    : `Paper ${action.order_type === "LIMIT_SIM" ? "Custom" : "Market"}`;
  return `
    <div class="paper-action-card">
      <div class="pac-main">
        <div class="pac-title">
          <span class="pac-badge">Suggested Action</span>
          <span class="mono ${sideCls}"><b>${escapeHtml(action.side)} ${action.qty} × ${escapeHtml(action.symbol)}</b></span>
          <span class="mono muted">${escapeHtml(pxText)}</span>
          <span class="tag-chip">${escapeHtml(actionLabel)}</span>
        </div>
        ${action.reason ? `<div class="pac-reason muted">${escapeHtml(action.reason)}</div>` : ""}
      </div>
      <button type="button" class="btn-accept-action" data-paper-action="${payloadAttr}">Accept Suggestion</button>
    </div>`;
}

function renderCoachRichHtml(text) {
  const raw = String(text || "");
  const fenceRe = /```paper-action\s*([\s\S]*?)```/gi;
  let lastIdx = 0;
  let out = "";
  let match;
  while ((match = fenceRe.exec(raw)) !== null) {
    const before = raw.slice(lastIdx, match.index);
    if (before.trim()) out += renderMarkdownSafe(before);
    let parsed = null;
    try {
      parsed = normalizePaperAction(JSON.parse(match[1].trim()));
    } catch {}
    if (parsed) {
      out += renderPaperActionCard(parsed);
    }
    lastIdx = fenceRe.lastIndex;
  }
  const tail = raw.slice(lastIdx);
  if (tail.trim()) out += renderMarkdownSafe(tail);
  return out;
}

let pendingConfirmedAction = null;

async function refreshActionModalEstimate() {
  if (!pendingConfirmedAction) return;
  const qtyRes = applyQtyValidation($("acm-qty"), $("acm-qty-error"), $("acm-confirm"));
  let price = Number($("acm-price")?.value || "0") || 0;
  if (price <= 0) {
    const q = (state.data?.watchlist || []).find((w) => w.symbol === pendingConfirmedAction.symbol);
    price = q?.ltp || 0;
  }
  if ($("acm-total-label")) $("acm-total-label").textContent = pendingConfirmedAction.side === "BUY" ? "Total Debit" : "Net Proceeds";
  if (!qtyRes.valid || !Number.isFinite(price) || price <= 0) {
    if ($("acm-gross")) $("acm-gross").textContent = "₹0.00";
    if ($("acm-charges")) $("acm-charges").textContent = "₹0.00";
    if ($("acm-total")) $("acm-total").textContent = "₹0.00";
    return;
  }
  const qty = qtyRes.qty;
  const gross = qty * price;
  if ($("acm-gross")) $("acm-gross").textContent = fmtINR(gross);
  try {
    const res = await fetch("/api/charges", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: pendingConfirmedAction.symbol, side: pendingConfirmedAction.side, qty, price }),
    });
    const data = await res.json();
    if (!res.ok) return;
    const ch = Number(data.charges?.total || 0);
    if ($("acm-charges")) $("acm-charges").textContent = fmtINR(ch);
    const total = pendingConfirmedAction.side === "BUY" ? gross + ch : Math.max(0, gross - ch);
    if ($("acm-total")) $("acm-total").textContent = fmtINR(total);
  } catch {}
}

function closeActionConfirmModal() {
  pendingConfirmedAction = null;
  const modal = $("action-confirm-modal");
  modal?.classList.add("hidden");
  const t = $("acm-toast");
  if (t) { t.classList.add("hidden"); t.textContent = ""; }
  restoreModalFocus(modal);
}

function openActionConfirmModal(action) {
  const modal = $("action-confirm-modal");
  if (!modal || !action) return;
  pendingConfirmedAction = { ...action };

  const q = (state.data?.watchlist || []).find((w) => w.symbol === action.symbol);
  const effectivePrice = action.price != null ? action.price : (q?.ltp || 0);

  if ($("acm-symbol")) $("acm-symbol").textContent = action.symbol;
  if ($("acm-side")) {
    $("acm-side").textContent = action.side;
    $("acm-side").className = action.side === "BUY" ? "pos" : "neg";
  }
  if ($("acm-type")) $("acm-type").textContent = action.order_type;
  if ($("acm-qty")) $("acm-qty").value = String(action.qty);
  if ($("acm-price")) {
    $("acm-price").value = effectivePrice > 0 ? Number(effectivePrice).toFixed(2) : "";
    $("acm-price").disabled = action.order_type === "MARKET";
  }
  if ($("acm-price-label")) {
    $("acm-price-label").textContent = action.order_type === "SL" ? "Trigger Price (₹)" : action.order_type === "LIMIT" ? "Limit Price (₹)" : "Est. LTP (₹)";
  }
  if ($("acm-tag")) $("acm-tag").textContent = action.tag || "coach";
  if ($("acm-note")) $("acm-note").value = action.note || "";
  if ($("acm-reason")) $("acm-reason").textContent = action.reason || "Review the exact simulated order parameters below before confirming.";
  const confirmBtn = $("acm-confirm");
  if (confirmBtn) {
    confirmBtn.disabled = false;
    confirmBtn.className = `btn-submit ${action.side === "BUY" ? "buy" : "sell"}`;
    const verb = action.order_type === "LIMIT" || action.order_type === "SL" ? `Queue ${action.order_type}` : "Confirm & Execute";
    confirmBtn.textContent = `${verb} ${action.side}`;
  }
  const t = $("acm-toast");
  if (t) { t.classList.add("hidden"); t.textContent = ""; }
  modal.classList.remove("hidden");
  activateModalFocus(modal);
  refreshActionModalEstimate();
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest?.("[data-paper-action]");
  if (!btn) return;
  try {
    const parsed = JSON.parse(btn.dataset.paperAction || "{}");
    const norm = normalizePaperAction(parsed);
    if (norm) openActionConfirmModal(norm);
  } catch {}
});
$("acm-close")?.addEventListener("click", closeActionConfirmModal);
$("acm-cancel")?.addEventListener("click", closeActionConfirmModal);
$("action-confirm-modal")?.addEventListener("click", (e) => {
  if (e.target === $("action-confirm-modal")) closeActionConfirmModal();
});
$("acm-qty")?.addEventListener("input", refreshActionModalEstimate);
$("acm-price")?.addEventListener("input", refreshActionModalEstimate);
$("acm-confirm")?.addEventListener("click", async () => {
  if (!pendingConfirmedAction) return;
  const btn = $("acm-confirm");
  const toast = $("acm-toast");
  btn.disabled = true;
  try {
    const qtyRes = applyQtyValidation($("acm-qty"), $("acm-qty-error"), btn);
    if (!qtyRes.valid) throw new Error(qtyRes.error);
    const qty = qtyRes.qty;
    const payload = {
      symbol: pendingConfirmedAction.symbol,
      side: pendingConfirmedAction.side,
      order_type: pendingConfirmedAction.order_type,
      qty,
      tag: pendingConfirmedAction.tag || "coach",
      note: ($("acm-note")?.value || "").trim(),
    };
    if (pendingConfirmedAction.order_type !== "MARKET") {
      const px = parseFloat($("acm-price")?.value || "0");
      if (!px || px <= 0) throw new Error("Price must be greater than 0.");
      payload.price = px;
    }
    const res = await fetch("/api/order", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Order failed");
    const msg = data.pending_order
      ? `Queued ${data.pending_order.order_type} ${data.pending_order.side} ${data.pending_order.qty} × ${data.pending_order.symbol} @ ${fmtINR(data.pending_order.price)}`
      : `${data.trade.side} ${data.trade.qty} × ${data.trade.symbol} @ ${fmtINR(data.trade.price)} (charges ${fmtINR(data.trade.charges)})`;
    if (toast) {
      toast.textContent = msg;
      toast.className = "toast ok";
    }
    showToast(msg, true);
    await fetchState();
    setTimeout(closeActionConfirmModal, 900);
  } catch (err) {
    if (toast) {
      toast.textContent = err.message || "Failed to execute suggested action.";
      toast.className = "toast err";
    }
    btn.disabled = false;
  }
});

function renderCoachChatMessages() {
  const box = $("cdw-messages");
  if (!box) return;
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  if (!state.coachChatMessages.length) {
    box.innerHTML = `<div class="cdw-empty">Ask about your portfolio, the active chart, or a trade idea. Uses your live paper-kite context (read-only).</div>`;
    return;
  }
  box.innerHTML = state.coachChatMessages
    .map((m, idx) => {
      const roleCls = m.error ? "error" : escapeHtml(m.role);
      const roleLabel = m.error ? "Error" : m.role === "user" ? "You" : `Coach${m.model ? ` · ${escapeHtml(m.model)}` : ""}`;
      const bodyHtml = m.role === "assistant" && !m.error
        ? `<div class="cdw-md" data-md-idx="${idx}">${m.content ? renderCoachRichHtml(m.content) : `<span class="cdw-typing">Thinking…</span>`}</div>`
        : escapeHtml(m.content);
      const copyBtn = m.role === "assistant" && !m.error && !m.streaming && m.content
        ? `<button type="button" class="cdw-copy-btn" data-copy-msg="${idx}">Copy</button>`
        : "";
      return `<div class="cdw-msg ${roleCls}"><div class="cdw-msg-head"><span class="cdw-msg-role">${roleLabel}</span>${copyBtn}</div>${bodyHtml}</div>`;
    })
    .join("");
  box.querySelectorAll("[data-copy-msg]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = state.coachChatMessages[Number(btn.dataset.copyMsg)];
      if (!m) return;
      try {
        await navigator.clipboard.writeText(m.content || "");
        btn.textContent = "Copied";
        setTimeout(() => { btn.textContent = "Copy"; }, 1400);
      } catch {
        btn.textContent = "Failed";
      }
    });
  });
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

function updateStreamingMessageNode(idx, msg) {
  const box = $("cdw-messages");
  if (!box) return;
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  const mdNode = box.querySelector(`[data-md-idx="${idx}"]`);
  if (!mdNode) {
    renderCoachChatMessages();
    return;
  }
  mdNode.innerHTML = msg.content ? renderCoachRichHtml(msg.content) : `<span class="cdw-typing">Thinking…</span>`;
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

async function sendCoachChat(text) {
  const prompt = (text || "").trim();
  if (!prompt) return;
  const sendBtn = $("cdw-send");
  const input = $("cdw-input");
  const history = state.coachChatMessages
    .filter((m) => !m.error && (m.role === "user" || m.role === "assistant"))
    .map((m) => ({ role: m.role, content: m.content }));
  history.push({ role: "user", content: prompt });

  state.coachChatMessages.push({ role: "user", content: prompt });
  const assistantMsg = { role: "assistant", content: "", model: "", streaming: true };
  state.coachChatMessages.push(assistantMsg);
  const assistantIdx = state.coachChatMessages.length - 1;
  renderCoachChatMessages();
  const box = $("cdw-messages");
  if (box) box.scrollTop = box.scrollHeight;
  if (input) {
    input.value = "";
    autoResizeCoachInput();
  }
  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.textContent = "…";
  }

  try {
    const res = await fetch("/api/coach/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        messages: history,
        symbol: state.activeSymbol,
        interval: state.interval,
        include_context: !!$("cdw-include-ctx")?.checked,
      }),
    });
    if (!res.ok || !res.body) {
      let errMsg = "Coach chat failed";
      try {
        const d = await res.json();
        errMsg = d.error || errMsg;
      } catch {}
      throw new Error(errMsg);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        let ev = null;
        try {
          ev = JSON.parse(line.slice(5).trim());
        } catch {
          continue;
        }
        if (ev.type === "meta" && ev.model) {
          assistantMsg.model = ev.model;
        } else if (ev.type === "delta" && ev.text) {
          assistantMsg.content += ev.text;
          updateStreamingMessageNode(assistantIdx, assistantMsg);
        } else if (ev.type === "done" && ev.model) {
          assistantMsg.model = ev.model;
        } else if (ev.type === "error") {
          assistantMsg.error = true;
          assistantMsg.content = ev.error || "Streaming error";
        }
      }
    }
    assistantMsg.streaming = false;
    if (!assistantMsg.content && !assistantMsg.error) {
      assistantMsg.error = true;
      assistantMsg.content = "Empty response from model.";
    }
  } catch (err) {
    assistantMsg.streaming = false;
    assistantMsg.error = true;
    assistantMsg.content = err.message || "Coach chat failed";
  } finally {
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.textContent = "Send";
    }
    renderCoachChatMessages();
  }
}

$("cdw-close")?.addEventListener("click", closeCoachDrawer);
$("coach-drawer-backdrop")?.addEventListener("click", closeCoachDrawer);
$("cdw-clear")?.addEventListener("click", () => {
  state.coachChatMessages = [];
  renderCoachChatMessages();
});
$("cdw-form")?.addEventListener("submit", (e) => {
  e.preventDefault();
  sendCoachChat($("cdw-input")?.value || "");
});
function autoResizeCoachInput() {
  const ta = $("cdw-input");
  if (!ta) return;
  ta.style.height = "auto";
  ta.style.height = `${Math.min(180, Math.max(38, ta.scrollHeight))}px`;
}

$("cdw-input")?.addEventListener("input", autoResizeCoachInput);
$("cdw-input")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendCoachChat($("cdw-input")?.value || "");
  }
});

// Resizable Coach drawer (desktop, persisted in localStorage)
const COACH_WIDTH_KEY = "paper-kite-coach-width";
const COACH_MIN_WIDTH = 340;
function clampCoachWidth(w) {
  const maxW = Math.max(COACH_MIN_WIDTH, Math.min(860, Math.floor(window.innerWidth * 0.92)));
  return Math.max(COACH_MIN_WIDTH, Math.min(maxW, Math.round(w)));
}
(function initCoachResize() {
  const drawer = $("coach-drawer");
  const handle = $("cdw-resize-handle");
  if (!drawer || !handle) return;
  try {
    const saved = Number(localStorage.getItem(COACH_WIDTH_KEY));
    if (saved >= COACH_MIN_WIDTH) drawer.style.width = `${clampCoachWidth(saved)}px`;
  } catch {}

  let dragging = false;
  handle.addEventListener("pointerdown", (e) => {
    if (window.matchMedia("(max-width: 768px)").matches) return;
    dragging = true;
    drawer.classList.add("resizing");
    document.body.classList.add("cdw-resizing");
    handle.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  handle.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const nextW = clampCoachWidth(window.innerWidth - e.clientX);
    drawer.style.width = `${nextW}px`;
  });
  function stopDrag(e) {
    if (!dragging) return;
    dragging = false;
    drawer.classList.remove("resizing");
    document.body.classList.remove("cdw-resizing");
    try {
      if (e && handle.hasPointerCapture(e.pointerId)) handle.releasePointerCapture(e.pointerId);
      const cur = parseInt(drawer.style.width, 10);
      if (cur >= COACH_MIN_WIDTH) localStorage.setItem(COACH_WIDTH_KEY, String(cur));
    } catch {}
  }
  handle.addEventListener("pointerup", stopDrag);
  handle.addEventListener("pointercancel", stopDrag);
  window.addEventListener("resize", () => {
    if (window.matchMedia("(max-width: 768px)").matches) return;
    const cur = parseInt(drawer.style.width, 10);
    if (cur >= COACH_MIN_WIDTH) drawer.style.width = `${clampCoachWidth(cur)}px`;
  });
})();
document.querySelectorAll(".cdw-chip").forEach((chip) => {
  chip.addEventListener("click", () => sendCoachChat(chip.dataset.prompt || ""));
});
$("cdw-inspect-ctx")?.addEventListener("click", async () => {
  const pre = $("cdw-ctx-pre");
  if (!pre) return;
  if (!pre.classList.contains("hidden")) {
    pre.classList.add("hidden");
    return;
  }
  pre.textContent = "Loading context…";
  pre.classList.remove("hidden");
  try {
    const res = await fetch(
      `/api/coach/context?symbol=${encodeURIComponent(state.activeSymbol)}&interval=${encodeURIComponent(state.interval)}`
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not load context");
    pre.textContent = JSON.stringify(data.context, null, 2);
  } catch (err) {
    pre.textContent = err.message;
  }
});

document.querySelectorAll(".qty-chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    const mode = chip.dataset.qtyMode;
    const val = Number(chip.dataset.qtyVal || 1);
    if (mode === "abs") {
      $("order-qty").value = String(val);
    } else if (state.data) {
      if (state.side === "SELL") {
        const owned = getOwnedQty(state.activeSymbol);
        const q = Math.max(1, Math.floor((owned * val) / 100));
        $("order-qty").value = owned > 0 ? String(q) : "1";
      } else {
        const price = parseFloat($("order-price").value || "0") || (getActiveQuote()?.ltp || 0);
        const cash = Number(state.data.summary.cash || 0);
        if (price > 0) {
          const budget = (cash * val) / 100;
          const q = Math.max(1, Math.floor(budget / (price * 1.002)));
          $("order-qty").value = String(q);
        }
      }
    }
    scheduleEstimate();
  });
});

document.querySelectorAll(".ind-chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    const id = chip.dataset.ind;
    if (state.activeInds.has(id)) {
      state.activeInds.delete(id);
      chip.classList.remove("active");
    } else {
      state.activeInds.add(id);
      chip.classList.add("active");
    }
    renderIndicators();
  });
});

const tagFilterSel = $("history-tag-filter");
if (tagFilterSel) {
  tagFilterSel.addEventListener("change", () => {
    state.tagFilter = tagFilterSel.value;
    renderHistory();
  });
}
const histSearchInput = $("history-search-filter");
if (histSearchInput) {
  histSearchInput.addEventListener("input", () => {
    state.historyFilters.search = histSearchInput.value;
    renderHistory();
  });
}
const histSymSel = $("history-symbol-filter");
if (histSymSel) {
  histSymSel.addEventListener("change", () => {
    state.historyFilters.symbol = histSymSel.value;
    renderHistory();
  });
}
const histSideSel = $("history-side-filter");
if (histSideSel) {
  histSideSel.addEventListener("change", () => {
    state.historyFilters.side = histSideSel.value;
    renderHistory();
  });
}
const histEntrySel = $("history-backdated-filter");
if (histEntrySel) {
  histEntrySel.addEventListener("change", () => {
    state.historyFilters.entry = histEntrySel.value;
    renderHistory();
  });
}
const histFromInput = $("history-from-filter");
if (histFromInput) {
  histFromInput.addEventListener("change", () => {
    state.historyFilters.from = histFromInput.value;
    renderHistory();
  });
}
const histToInput = $("history-to-filter");
if (histToInput) {
  histToInput.addEventListener("change", () => {
    state.historyFilters.to = histToInput.value;
    renderHistory();
  });
}
const histClearBtn = $("history-clear-filters");
if (histClearBtn) {
  histClearBtn.addEventListener("click", () => {
    state.tagFilter = "";
    state.historyFilters = { search: "", symbol: "", side: "", entry: "", from: "", to: "" };
    if (tagFilterSel) tagFilterSel.value = "";
    if (histSearchInput) histSearchInput.value = "";
    if (histSymSel) histSymSel.value = "";
    if (histSideSel) histSideSel.value = "";
    if (histEntrySel) histEntrySel.value = "";
    if (histFromInput) histFromInput.value = "";
    if (histToInput) histToInput.value = "";
    renderHistory();
  });
}

// Collapsible watchlist rail (persisted in localStorage)
(function initWatchlistCollapse() {
  const workspaceEl = document.querySelector(".workspace");
  const toggleBtn = $("btn-wl-collapse");
  const headerEl = document.querySelector("#watchlist-panel .wl-header");
  if (!workspaceEl || !toggleBtn) return;

  const STORAGE_KEY = "paper-kite-wl-collapsed";

  function applyCollapsed(collapsed, save = false) {
    workspaceEl.classList.toggle("watchlist-collapsed", collapsed);
    toggleBtn.textContent = collapsed ? "»" : "«";
    toggleBtn.title = collapsed ? "Expand watchlist" : "Collapse watchlist";
    toggleBtn.setAttribute("aria-label", toggleBtn.title);
    toggleBtn.setAttribute("aria-expanded", String(!collapsed));
    if (save) {
      try {
        localStorage.setItem(STORAGE_KEY, collapsed ? "1" : "0");
      } catch {}
    }
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  }

  let initial = false;
  try {
    initial = localStorage.getItem(STORAGE_KEY) === "1";
  } catch {}
  applyCollapsed(initial, false);

  toggleBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    applyCollapsed(!workspaceEl.classList.contains("watchlist-collapsed"), true);
  });

  if (headerEl) {
    headerEl.addEventListener("click", () => {
      if (workspaceEl.classList.contains("watchlist-collapsed")) {
        applyCollapsed(false, true);
      }
    });
  }
})();

$("btn-submit").addEventListener("click", async () => {
  const btn = $("btn-submit");
  const qtyRes = applyQtyValidation($("order-qty"), $("order-qty-error"), btn);
  if (!qtyRes.valid) {
    showToast(qtyRes.error, false);
    $("order-qty")?.focus();
    return;
  }
  btn.disabled = true;
  try {
    const qty = qtyRes.qty;
    const otype = $("order-type").value;
    const tradeDate = ($("order-date")?.value || "").trim();
    const payload = {
      symbol: state.activeSymbol,
      side: state.side,
      order_type: otype,
      qty,
      tag: ($("order-tag")?.value || "").trim(),
      note: $("order-note").value.trim(),
    };
    if (tradeDate) payload.trade_date = tradeDate;
    if (otype !== "MARKET" || tradeDate) payload.price = parseFloat($("order-price").value);
    const res = await fetch("/api/order", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Order failed");
    if (data.pending_order) {
      const o = data.pending_order;
      showToast(`Queued ${o.order_type} ${o.side} ${o.qty} x ${o.symbol} @ ${fmtINR(o.price)}`, true);
    } else {
      const t = data.trade;
      const bdSuffix = t.backdated ? ` [${t.timestamp.slice(0, 10)}]` : "";
      showToast(`${t.side} ${t.qty} x ${t.symbol} @ ${fmtINR(t.price)} (charges ${fmtINR(t.charges)})${bdSuffix}`, true);
    }
    $("order-note").value = "";
    if ($("order-tag")) $("order-tag").value = "";
    if ($("order-date")) {
      $("order-date").value = "";
      const dh = $("order-date-hint");
      if (dh) { dh.textContent = ""; dh.classList.add("hidden"); }
    }
    await fetchState();
  } catch (err) {
    showToast(err.message, false);
  } finally {
    const stillValid = validateOrderQty($("order-qty")?.value).valid;
    btn.disabled = !stillValid;
  }
});

function showWlMsg(msg, ok = true) {
  const el = $("wl-msg");
  if (!el) return;
  el.textContent = msg;
  el.className = `wl-msg ${ok ? "ok" : "err"}`;
  clearTimeout(showWlMsg._t);
  showWlMsg._t = setTimeout(() => el.classList.add("hidden"), 4500);
}

function hideSearchResults() {
  const box = $("wl-search-results");
  if (box) box.classList.add("hidden");
  const input = $("symbol-input");
  if (input) {
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
}

async function addAndSelectSymbol(sym) {
  const clean = (sym || "").trim();
  if (!clean) return;
  const input = $("symbol-input");
  try {
    const res = await fetch("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "add", symbol: clean }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not add symbol");
    input.value = "";
    hideSearchResults();
    showWlMsg(`Added ${data.symbol}`, true);
    await fetchState();
    await selectSymbol(data.symbol);
  } catch (err) {
    showWlMsg(err.message, false);
  }
}

let _wlSearchTimer = null;
let _wlSearchSeq = 0;

function renderSearchResults(results) {
  const box = $("wl-search-results");
  if (!box) return;
  const existing = new Set((state.data?.watchlist || []).map((w) => w.symbol));
  box.innerHTML = "";
  if (!results.length) {
    const empty = document.createElement("div");
    empty.className = "wl-sr-empty";
    empty.textContent = "No matching NSE/BSE equity or ETF found.";
    box.appendChild(empty);
    box.classList.remove("hidden");
    return;
  }
  results.forEach((item) => {
    const isAdded = existing.has(item.symbol);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "wl-sr-item";
    btn.setAttribute("role", "option");
    btn.innerHTML = `
      <div class="wl-sr-main">
        <div class="wl-sr-top">
          <span class="wl-sr-sym">${escapeHtml(item.tradingsymbol)}</span>
          <span class="wl-sr-ex">${escapeHtml(item.exchange)}</span>
        </div>
        <div class="wl-sr-name">${escapeHtml(item.name || item.symbol)}</div>
      </div>
      <span class="wl-sr-badge ${isAdded ? "added" : ""}">${isAdded ? "Open" : "+ Add"}</span>
    `;
    btn.addEventListener("click", async () => {
      if (isAdded) {
        $("symbol-input").value = "";
        hideSearchResults();
        await selectSymbol(item.symbol);
      } else {
        await addAndSelectSymbol(item.symbol);
      }
    });
    box.appendChild(btn);
  });
  box.classList.remove("hidden");
}

$("symbol-input").addEventListener("input", () => {
  const q = $("symbol-input").value.trim();
  clearTimeout(_wlSearchTimer);
  if (q.length < 2) {
    hideSearchResults();
    return;
  }
  const seq = ++_wlSearchSeq;
  _wlSearchTimer = setTimeout(async () => {
    try {
      const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=10`);
      const data = await res.json();
      if (seq !== _wlSearchSeq) return;
      if (!res.ok) throw new Error(data.error || "Search failed");
      renderSearchResults(data.results || []);
    } catch (err) {
      if (seq !== _wlSearchSeq) return;
      showWlMsg(err.message, false);
      hideSearchResults();
    }
  }, 180);
});

$("symbol-input").addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideSearchResults();
});

document.addEventListener("click", (e) => {
  const wrap = $("wl-search-wrap");
  if (wrap && !wrap.contains(e.target)) hideSearchResults();
});

$("add-symbol-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const sym = $("symbol-input").value.trim();
  if (!sym) return;
  await addAndSelectSymbol(sym);
});

document.querySelectorAll("#tf-group button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#tf-group button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.interval = btn.dataset.interval;
    loadCandles();
  });
});

function bindTablistKeyboard(selector, onActivate) {
  const tabs = Array.from(document.querySelectorAll(selector));
  tabs.forEach((tab, idx) => {
    tab.addEventListener("keydown", (e) => {
      let nextIdx = idx;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = tabs.length - 1;
      else return;
      e.preventDefault();
      const target = tabs[nextIdx];
      target.focus();
      onActivate(target);
    });
  });
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => activateBottomTab(tab.dataset.tab));
});
bindTablistKeyboard(".tab", (t) => activateBottomTab(t.dataset.tab));

$("btn-refresh").addEventListener("click", async () => {
  kiteBannerDismissed = false;
  await fetchState();
  await loadCandles();
});

const kbCopy = $("kb-copy");
if (kbCopy) {
  kbCopy.addEventListener("click", async () => {
    const cmd = state.data?.kite_status?.reauth_cmd || "kite auth login";
    try {
      await navigator.clipboard.writeText(cmd);
      kbCopy.textContent = "Copied!";
      setTimeout(() => { kbCopy.textContent = "Copy cmd"; }, 1800);
    } catch {
      kbCopy.textContent = cmd;
    }
  });
}
const kbRetry = $("kb-retry");
if (kbRetry) {
  kbRetry.addEventListener("click", async () => {
    kiteBannerDismissed = false;
    await fetchState();
    await loadCandles();
  });
}
const kbDismiss = $("kb-dismiss");
if (kbDismiss) {
  kbDismiss.addEventListener("click", () => {
    kiteBannerDismissed = true;
    const banner = $("kite-auth-banner");
    if (banner) banner.classList.add("hidden");
  });
}

function initialsFrom(name, email) {
  const src = (name || email || "U").trim();
  const parts = src.split(/[\s.@_-]+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return src.slice(0, 2).toUpperCase();
}

async function fetchProfile() {
  try {
    const res = await fetch("/api/me");
    if (!res.ok) return;
    const me = await res.json();
    const authMode = me.auth_mode || (me.oidc_enabled ? "oidc" : "none");
    const displayName = me.name || me.email || "Local Trader";
    const initials = initialsFrom(displayName, me.email);
    $("profile-initials").textContent = initials;
    $("pm-initials").textContent = initials;
    $("profile-label").textContent = displayName.split(" ")[0];
    $("pm-name").textContent = displayName;
    $("pm-email").textContent = me.email || (authMode === "none" ? "Local session (no login)" : "Password session");
    $("pm-provider").textContent = me.provider || "—";

    const pmMeta = $("pm-meta");
    const pmGroupsRow = $("pm-row-groups");
    const pmExpRow = $("pm-row-exp");
    const pmActions = $("pm-actions");
    if (pmMeta) pmMeta.classList.toggle("hidden", authMode === "none");
    if (pmGroupsRow) pmGroupsRow.classList.toggle("hidden", authMode !== "oidc");
    if (pmExpRow) pmExpRow.classList.toggle("hidden", authMode === "none");
    if (pmActions) pmActions.classList.toggle("hidden", authMode === "none");

    const groupsEl = $("pm-groups");
    groupsEl.innerHTML = "";
    const groups = Array.isArray(me.groups) ? me.groups : [];
    if (!groups.length) {
      groupsEl.textContent = "—";
    } else {
      groups.forEach((g) => {
        const chip = document.createElement("span");
        chip.className = "pm-chip";
        chip.textContent = g;
        groupsEl.appendChild(chip);
      });
    }
    if (me.exp) {
      const d = new Date(Number(me.exp) * 1000);
      $("pm-exp").textContent = d.toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
    } else {
      $("pm-exp").textContent = "—";
    }
  } catch (err) {
    console.error("Profile load error:", err);
  }
}

const profileWrap = $("profile-wrap");
const profileBtn = $("btn-profile");
const profileMenu = $("profile-menu");
profileBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  const open = profileMenu.classList.toggle("hidden") === false;
  profileBtn.setAttribute("aria-expanded", String(open));
});
document.addEventListener("click", (e) => {
  if (!profileWrap.contains(e.target)) {
    profileMenu.classList.add("hidden");
    profileBtn.setAttribute("aria-expanded", "false");
  }
});

const FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
const _modalFocusStack = new WeakMap();

function activateModalFocus(container) {
  if (!container) return;
  _modalFocusStack.set(container, document.activeElement);
  requestAnimationFrame(() => {
    const first = container.querySelector(FOCUSABLE_SEL);
    if (first && typeof first.focus === "function") first.focus();
  });
}

function restoreModalFocus(container) {
  if (!container) return;
  const prev = _modalFocusStack.get(container);
  _modalFocusStack.delete(container);
  if (prev && typeof prev.focus === "function") {
    try { prev.focus(); } catch {}
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "Tab") return;
  const activeModal = [
    $("action-confirm-modal"),
    $("welcome-modal"),
    $("guide-modal"),
    $("coach-drawer"),
  ].find((el) => el && !el.classList.contains("hidden"));
  if (!activeModal) return;
  const items = Array.from(activeModal.querySelectorAll(FOCUSABLE_SEL)).filter((el) => el.offsetParent !== null);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
});

const guideModal = $("guide-modal");
$("btn-guide").addEventListener("click", () => {
  guideModal.classList.remove("hidden");
  activateModalFocus(guideModal);
});
$("guide-close").addEventListener("click", () => {
  guideModal.classList.add("hidden");
  restoreModalFocus(guideModal);
});

function closeProfileMenu() {
  profileMenu.classList.add("hidden");
  profileBtn.setAttribute("aria-expanded", "false");
}

// Global hints toggle (persisted in localStorage, ON by default for learners)
const hintsBtn = $("btn-hints");
const pmHints = $("pm-hints");
const pmHintsState = $("pm-hints-state");
function applyHints(enabled) {
  document.documentElement.setAttribute("data-hints", enabled ? "on" : "off");
  hintsBtn.classList.toggle("active", enabled);
  hintsBtn.innerHTML = `<span class="btn-ico">💡</span><span class="btn-text"> Hints: ${enabled ? "On" : "Off"}</span>`;
  if (pmHintsState) pmHintsState.textContent = enabled ? "On" : "Off";
  try { localStorage.setItem("paper_kite_hints", enabled ? "on" : "off"); } catch {}
}
let hintsEnabled = true;
try { hintsEnabled = localStorage.getItem("paper_kite_hints") !== "off"; } catch {}
applyHints(hintsEnabled);
function toggleHints() {
  hintsEnabled = !hintsEnabled;
  applyHints(hintsEnabled);
}
hintsBtn.addEventListener("click", toggleHints);
if (pmHints) pmHints.addEventListener("click", toggleHints);

const pmGuide = $("pm-guide");
if (pmGuide) {
  pmGuide.addEventListener("click", () => {
    closeProfileMenu();
    guideModal.classList.remove("hidden");
  });
}
guideModal.addEventListener("click", (e) => {
  if (e.target === guideModal) guideModal.classList.add("hidden");
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    guideModal.classList.add("hidden");
    closeActionConfirmModal();
    closeExplainModal();
    closeCoachDrawer();
    closeSettingsModal();
    closeProfileMenu();
  }
});

const THEME_STORAGE_KEY = "paper-kite-theme";

function applyTheme(theme, persist = true) {
  const next = theme === "light" ? "light" : "dark";
  const isLight = next === "light";
  document.documentElement.setAttribute("data-theme", next);
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {}
  }
  const themeMeta = document.querySelector('meta[name="theme-color"]');
  if (themeMeta) themeMeta.setAttribute("content", isLight ? "#ffffff" : "#111621");
  const btnTheme = $("btn-theme");
  if (btnTheme) btnTheme.textContent = isLight ? "☾" : "☀";
  const pmThemeLabel = $("pm-theme-label");
  const pmThemeState = $("pm-theme-state");
  if (pmThemeLabel) pmThemeLabel.textContent = isLight ? "☾ Dark Mode" : "☀ Light Mode";
  if (pmThemeState) pmThemeState.textContent = isLight ? "Light" : "Dark";

  const chartOpts = {
    layout: { textColor: isLight ? "#475569" : "#94a3b8" },
    grid: {
      vertLines: { color: isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)" },
      horzLines: { color: isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)" },
    },
    rightPriceScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
    timeScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
  };
  if (state.chart) state.chart.applyOptions(chartOpts);
  if (state.equityChart) state.equityChart.applyOptions(chartOpts);
}

function toggleTheme() {
  const next = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
  applyTheme(next, true);
}

// Sync UI labels with saved theme on boot
try {
  const savedTheme = localStorage.getItem(THEME_STORAGE_KEY);
  if (savedTheme === "light" || savedTheme === "dark") {
    applyTheme(savedTheme, false);
  }
} catch {}
$("btn-theme").addEventListener("click", toggleTheme);
const pmTheme = $("pm-theme");
if (pmTheme) pmTheme.addEventListener("click", toggleTheme);

// Full-page Settings & MCP Monitoring view
const settingsPage = $("settings-page");
let settingsTimer = null;
let lastSettingsData = null;
const VALID_SETTINGS_TABS = new Set(["general", "coach", "mcp", "monitoring", "auth", "system"]);

function showSettingsToast(msg, ok = true) {
  const el = $("settings-toast");
  if (!el) return;
  el.textContent = msg;
  el.className = `toast ${ok ? "ok" : "err"}`;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 4500);
}

function fmtUptime(sec) {
  const s = Math.max(0, Number(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${rem}s`;
  return `${rem}s`;
}

function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(2)} MB`;
}

function renderSettings(d) {
  lastSettingsData = d;
  // General
  const g = d.general;
  $("sg-mode").textContent = g.mode;
  $("sg-start").textContent = fmtINR(g.starting_cash);
  $("sg-counts").textContent = `${g.holding_count} holdings · ${g.trade_count} trades · ${g.watchlist_count} watched · ${g.snapshot_count} snapshots`;
  $("sg-bind").textContent = `${g.host}:${g.port}`;
  $("sg-kite").textContent = g.kite_cli_available ? `Kite CLI: ${g.kite_cli_path}` : "Kite CLI: Not found on PATH";
  $("sg-ledger").textContent = g.ledger_path;
  $("sg-ledger-size").textContent = `Size: ${fmtBytes(g.ledger_size_bytes)}`;

  // Coach settings
  const cc = d.coach;
  if (cc) {
    if ($("ccfg-enabled")) $("ccfg-enabled").checked = !!cc.enabled;
    if ($("ccfg-socratic")) $("ccfg-socratic").checked = !!cc.socratic_prompts;
    if ($("ccfg-tone") && document.activeElement !== $("ccfg-tone")) $("ccfg-tone").value = cc.tone || "teacher";
    if ($("ccfg-max-pos") && document.activeElement !== $("ccfg-max-pos")) $("ccfg-max-pos").value = cc.max_position_pct ?? 25;
    if ($("ccfg-fee-warn") && document.activeElement !== $("ccfg-fee-warn")) $("ccfg-fee-warn").value = cc.fee_drag_warn_pct ?? 0.25;
    if ($("ccfg-cash-deploy") && document.activeElement !== $("ccfg-cash-deploy")) $("ccfg-cash-deploy").value = cc.cash_deploy_warn_pct ?? 50;
    if ($("ccfg-rsi-ob") && document.activeElement !== $("ccfg-rsi-ob")) $("ccfg-rsi-ob").value = cc.rsi_overbought ?? 70;
    if ($("ccfg-rsi-os") && document.activeElement !== $("ccfg-rsi-os")) $("ccfg-rsi-os").value = cc.rsi_oversold ?? 30;
    if ($("ccfg-llm-provider") && document.activeElement !== $("ccfg-llm-provider")) $("ccfg-llm-provider").value = cc.llm_provider || "openrouter";
    if ($("ccfg-llm-model") && document.activeElement !== $("ccfg-llm-model")) $("ccfg-llm-model").value = cc.llm_model || "deepseek/deepseek-chat";
    if ($("ccfg-base-url") && document.activeElement !== $("ccfg-base-url")) $("ccfg-base-url").value = cc.base_url || "";
    if ($("ccfg-env-path") && cc.env_file_path) $("ccfg-env-path").textContent = cc.env_file_path;
    const keyPill = $("ccfg-key-status");
    if (keyPill) {
      if (cc.llm_provider === "local") {
        keyPill.textContent = cc.base_url ? "Local endpoint set" : "Local (key optional)";
        keyPill.className = "s-pill ok";
      } else {
        keyPill.textContent = cc.api_key_configured ? "Key configured" : "Not set";
        keyPill.className = `s-pill ${cc.api_key_configured ? "ok" : "off"}`;
      }
    }
    const keyLbl = $("ccfg-api-key-label");
    if (keyLbl) {
      keyLbl.textContent = cc.llm_provider === "local" ? "API Key (optional for local)" : "API Key (write-only)";
    }
  }

  // MCP
  const m = d.mcp;
  const online = !!(m.live_health && m.live_health.ok);
  const dot = $("mcp-status-dot");
  dot.className = `status-dot ${online ? "online" : "offline"}`;
  $("mcp-status-title").textContent = online ? "MCP Server Online" : "MCP Server Offline";
  $("mcp-status-sub").textContent = online
    ? `Responding in ${m.live_health.latency_ms} ms · ${m.capabilities.tools} tools, ${m.capabilities.resources} resources, ${m.capabilities.prompts} prompts`
    : (m.live_health?.error || "Local health check failed");

  $("mcp-caps").textContent = `${m.capabilities.tools}T / ${m.capabilities.resources}R / ${m.capabilities.prompts}P`;
  $("mcp-local-health").textContent = online ? `OK · ${m.live_health.latency_ms} ms` : "OFFLINE";
  $("mcp-local-health").className = `s-val mono ${online ? "pos" : "neg"}`;
  $("mcp-local-url").textContent = m.local_url;
  $("mcp-public-host").textContent = m.public_host || "Not configured";
  $("mcp-launchd").textContent = m.launchd?.loaded ? (m.launchd.pid ? `PID ${m.launchd.pid}` : "Loaded") : "Not loaded";

  $("mcp-bearer-ep").textContent = m.bearer_endpoint || "—";
  $("mcp-secret-ep").textContent = m.secret_path_endpoint || "Not configured";
  $("mcp-env-path").textContent = m.env_file_path;
  $("mcp-secrets-badge").textContent = (m.token_configured && m.secret_path_configured) ? "Tokens configured" : "Missing tokens";
  $("mcp-stdio-pre").textContent = JSON.stringify(m.stdio_snippet, null, 2);

  // Only populate form inputs if user isn't actively typing in them
  const hostInput = $("mcp-public-host-input");
  const rlInput = $("mcp-rate-limit-input");
  if (document.activeElement !== hostInput) hostInput.value = m.public_host || "";
  if (document.activeElement !== rlInput) rlInput.value = m.rate_limit_per_min ?? 60;

  const clientList = $("mcp-clients-list");
  clientList.innerHTML = (m.clients || [])
    .map((c) => `
      <div class="s-client-row">
        <div>
          <div style="font-weight:600;font-size:12.5px;">${escapeHtml(c.name)}</div>
          <div class="s-sub code-mono" style="font-size:10.5px;word-break:break-all;">${escapeHtml(c.path)}</div>
        </div>
        <span class="s-pill ${c.registered ? "ok" : "off"}">${c.registered ? `Registered (${escapeHtml(c.transport)})` : "Not added"}</span>
      </div>`)
    .join("");

  // Logs
  $("log-mcp-err").textContent = (m.logs?.err || []).join("\n") || "No stderr entries";
  $("log-mcp-out").textContent = (m.logs?.out || []).join("\n") || "No stdout entries";
  $("log-web-err").textContent = (d.system?.web_logs?.err || []).join("\n") || "No stderr entries";
  $("log-web-out").textContent = (d.system?.web_logs?.out || []).join("\n") || "No stdout entries";

  // Auth & Security
  const a = d.auth;
  $("sa-enabled").textContent = a.oidc_enabled ? "Enabled (SSO required)" : "Disabled (local mode)";
  $("sa-provider").textContent = `Provider: ${a.provider_name || "Pocket ID"}`;
  $("sa-issuer").textContent = a.issuer || "—";
  $("sa-client").textContent = a.client_id ? `Client ID: ${a.client_id}` : "Client ID: —";
  $("sa-group").textContent = a.allowed_group || "No group restriction";
  $("sa-emails").textContent = `${a.allowed_emails_count} allowlisted email(s)`;
  $("sa-ttl").textContent = `${Math.round(Number(a.session_ttl_seconds || 0) / 86400)} days`;
  $("sa-env-exists").textContent = a.env_file_exists ? "oidc.env found (mode 0600)" : "oidc.env not found";

  // Kite Connect API Session
  renderKiteConnectStatus(d.kite_connect || {});

  // System
  const sy = d.system;
  $("sy-python").textContent = `Python ${sy.python_version}`;
  $("sy-platform").textContent = sy.platform;
  $("sy-uptime").textContent = fmtUptime(sy.server_uptime_sec);
  $("sy-web-pid").textContent = sy.web_launchd?.pid ? `Web PID ${sy.web_launchd.pid}` : "Web service loaded";
  $("sy-mcp-pid").textContent = sy.mcp_launchd?.pid ? `PID ${sy.mcp_launchd.pid}` : "Stopped";
}

async function fetchSettingsStatus() {
  try {
    const res = await fetch("/api/settings/status");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to load settings");
    renderSettings(data);
  } catch (err) {
    showSettingsToast(err.message, false);
  }
}

function startSettingsPolling() {
  stopSettingsPolling();
  if ($("mon-autorefresh")?.checked) {
    settingsTimer = setInterval(fetchSettingsStatus, 10000);
  }
}

function stopSettingsPolling() {
  if (settingsTimer) {
    clearInterval(settingsTimer);
    settingsTimer = null;
  }
}

function openSettingsModal(tab = "general", updateHash = true) {
  closeProfileMenu();
  const safeTab = VALID_SETTINGS_TABS.has(tab) ? tab : "general";
  document.body.setAttribute("data-page", "settings");
  settingsPage.classList.remove("hidden");
  switchSettingsTab(safeTab, updateHash);
  fetchSettingsStatus();
  startSettingsPolling();
}

function closeSettingsModal(updateHash = true) {
  document.body.setAttribute("data-page", "trading");
  settingsPage.classList.add("hidden");
  stopSettingsPolling();
  if (updateHash && location.hash.startsWith("#settings")) {
    history.pushState("", document.title, location.pathname + location.search);
  }
  if (state.chart) {
    requestAnimationFrame(() => {
      const el = $("chart-container");
      if (el && el.clientWidth > 0 && el.clientHeight > 0) {
        state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
        state.chart.timeScale().fitContent();
      }
    });
  }
}

function switchSettingsTab(tab, updateHash = true) {
  const safeTab = VALID_SETTINGS_TABS.has(tab) ? tab : "general";
  document.querySelectorAll("#settings-tabs .stab").forEach((b) => {
    const active = b.dataset.stab === safeTab;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
    b.setAttribute("tabindex", active ? "0" : "-1");
  });
  document.querySelectorAll(".stab-pane").forEach((p) => {
    p.classList.toggle("hidden", p.id !== `stab-${safeTab}`);
  });
  if (safeTab === "coach") {
    fetchOpenRouterUsage();
  }
  if (updateHash) {
    history.replaceState(null, "", `#settings/${safeTab}`);
  }
}

const btnSettings = $("btn-settings");
const pmSettings = $("pm-settings");
function fmtUSD(val) {
  if (val == null || Number.isNaN(Number(val))) return "—";
  const n = Number(val);
  if (n > 0 && n < 0.01) return `$${n.toFixed(4)}`;
  return `$${n.toFixed(4).replace(/(\.\d{2})00$/, "$1")}`;
}

async function fetchOpenRouterUsage() {
  const statusEl = $("ccfg-or-status");
  const refreshBtn = $("ccfg-or-refresh");
  if (!statusEl) return;
  if (refreshBtn) refreshBtn.disabled = true;
  statusEl.textContent = "Fetching OpenRouter key usage…";
  try {
    const res = await fetch("/api/settings/coach/usage");
    const data = await res.json();
    if (!data.ok) {
      ["ccfg-or-total", "ccfg-or-daily", "ccfg-or-monthly", "ccfg-or-remaining"].forEach((id) => {
        if ($(id)) $(id).textContent = "—";
      });
      if ($("ccfg-or-label")) $("ccfg-or-label").textContent = "Key: —";
      if ($("ccfg-or-weekly")) $("ccfg-or-weekly").textContent = "Weekly: —";
      if ($("ccfg-or-limit")) $("ccfg-or-limit").textContent = "Cap: —";
      if ($("ccfg-or-tier")) $("ccfg-or-tier").classList.add("hidden");
      statusEl.textContent = data.error || "Usage unavailable.";
      return;
    }
    if ($("ccfg-or-total")) $("ccfg-or-total").textContent = fmtUSD(data.usage);
    if ($("ccfg-or-daily")) $("ccfg-or-daily").textContent = data.usage_daily != null ? fmtUSD(data.usage_daily) : "—";
    if ($("ccfg-or-monthly")) $("ccfg-or-monthly").textContent = data.usage_monthly != null ? fmtUSD(data.usage_monthly) : "—";
    if ($("ccfg-or-weekly")) $("ccfg-or-weekly").textContent = data.usage_weekly != null ? `Weekly: ${fmtUSD(data.usage_weekly)}` : "Weekly: —";
    if ($("ccfg-or-label")) $("ccfg-or-label").textContent = data.label ? `Key: ${data.label}` : "Key: Active";
    if ($("ccfg-or-remaining")) {
      $("ccfg-or-remaining").textContent = data.limit_remaining != null ? fmtUSD(data.limit_remaining) : "No cap";
    }
    if ($("ccfg-or-limit")) {
      $("ccfg-or-limit").textContent = data.limit != null ? `Cap: ${fmtUSD(data.limit)}` : "Cap: Unlimited";
    }
    if ($("ccfg-or-tier")) {
      $("ccfg-or-tier").classList.toggle("hidden", !data.is_free_tier);
    }
    statusEl.textContent = `Updated at ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    statusEl.textContent = err.message || "Failed to fetch OpenRouter usage.";
  } finally {
    if (refreshBtn) refreshBtn.disabled = false;
  }
}

$("ccfg-or-refresh")?.addEventListener("click", fetchOpenRouterUsage);

function renderKiteConnectStatus(kc) {
  const statusEl = $("skc-status");
  if (!statusEl) return;
  if (!kc.configured) {
    statusEl.textContent = "Not configured";
  } else if (!kc.session_present) {
    statusEl.textContent = "Disconnected";
  } else if (kc.verified === true) {
    statusEl.textContent = "Active (verified)";
  } else if (kc.verified === false) {
    statusEl.textContent = "Expired / Error";
  } else {
    statusEl.textContent = "Session saved";
  }
  const userLabel = [kc.user_name, kc.user_id ? `(${kc.user_id})` : ""].filter(Boolean).join(" ");
  $("skc-user").textContent = userLabel || (kc.configured ? "Click Connect Kite API to log in" : (kc.env_file_path || "Missing ~/.config/kite-connect/.env"));
  $("skc-margin").textContent =
    typeof kc.equity_net_margin === "number" ? `₹${kc.equity_net_margin.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : "—";
  $("skc-login-time").textContent = kc.login_time ? `Login: ${kc.login_time}` : (kc.verify_error || "Not verified yet");
  $("skc-meta").textContent = `Redirect URL: ${kc.redirect_url || "http://localhost:8795/callback"}`;
  const connectBtn = $("skc-connect-btn");
  if (connectBtn) {
    if (kc.login_url) {
      connectBtn.href = kc.login_url;
      connectBtn.classList.remove("hidden");
    } else {
      connectBtn.href = "#";
      connectBtn.classList.add("hidden");
    }
  }
}

$("skc-verify-btn")?.addEventListener("click", async () => {
  try {
    const res = await fetch("/api/kite-connect/status?verify=1");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to verify Kite Connect session");
    renderKiteConnectStatus(data);
    showSettingsToast(data.verified ? "Kite Connect session verified." : (data.verify_error || "No active Kite Connect session."), Boolean(data.verified));
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

$("skc-logout-btn")?.addEventListener("click", async () => {
  try {
    const res = await fetch("/api/kite-connect/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to disconnect Kite Connect session");
    renderKiteConnectStatus(data.status || {});
    showSettingsToast("Kite Connect session cleared.", true);
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

if (btnSettings) btnSettings.addEventListener("click", () => openSettingsModal("general"));
if (pmSettings) pmSettings.addEventListener("click", () => openSettingsModal("mcp"));
$("settings-close").addEventListener("click", () => closeSettingsModal());
$("settings-refresh").addEventListener("click", fetchSettingsStatus);
document.querySelectorAll("#settings-tabs .stab").forEach((b) => {
  b.addEventListener("click", () => switchSettingsTab(b.dataset.stab));
});
bindTablistKeyboard("#settings-tabs .stab", (b) => switchSettingsTab(b.dataset.stab));
$("mon-autorefresh").addEventListener("change", () => {
  if (document.body.getAttribute("data-page") === "settings") startSettingsPolling();
});
window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#settings")) {
    const tab = location.hash.split("/")[1] || "general";
    openSettingsModal(tab, false);
  } else if (document.body.getAttribute("data-page") === "settings") {
    closeSettingsModal(false);
  }
});
$("sg-toggle-hints").addEventListener("click", toggleHints);
$("sg-toggle-theme").addEventListener("click", toggleTheme);

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    showSettingsToast(`Copied ${label} to clipboard`, true);
  } catch {
    showSettingsToast(`Could not copy ${label}`, false);
  }
}
$("mcp-copy-bearer").addEventListener("click", () => {
  if (lastSettingsData?.mcp?.bearer_endpoint) copyText(lastSettingsData.mcp.bearer_endpoint, "Bearer URL");
});
$("mcp-copy-stdio").addEventListener("click", () => {
  if (lastSettingsData?.mcp?.stdio_snippet) copyText(JSON.stringify(lastSettingsData.mcp.stdio_snippet, null, 2), "stdio JSON");
});

$("mcp-btn-probe").addEventListener("click", async () => {
  try {
    const res = await fetch("/api/settings/mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "probe" }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Probe failed");
    const pub = data.public;
    $("mcp-local-health").textContent = data.local.ok ? `OK · ${data.local.latency_ms} ms` : "FAIL";
    $("mcp-local-health").className = `s-val mono ${data.local.ok ? "pos" : "neg"}`;
    if (pub) {
      $("mcp-public-health").textContent = pub.ok ? `OK · ${pub.latency_ms} ms` : `FAIL (${pub.status_code || "err"})`;
      $("mcp-public-health").className = `s-val mono ${pub.ok ? "pos" : "neg"}`;
    } else {
      $("mcp-public-health").textContent = "Not set";
    }
    showSettingsToast("Endpoint probe complete", !!(data.local.ok && (!pub || pub.ok)));
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

$("mcp-btn-restart").addEventListener("click", async () => {
  const btn = $("mcp-btn-restart");
  btn.disabled = true;
  try {
    const res = await fetch("/api/settings/mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "restart" }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Restart failed");
    showSettingsToast(data.health?.ok ? "MCP server restarted and healthy" : "Restarted, awaiting health check", !!data.health?.ok);
    await fetchSettingsStatus();
  } catch (err) {
    showSettingsToast(err.message, false);
  } finally {
    btn.disabled = false;
  }
});

$("coach-config-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const payload = {
      enabled: !!$("ccfg-enabled")?.checked,
      socratic_prompts: !!$("ccfg-socratic")?.checked,
      tone: $("ccfg-tone")?.value || "teacher",
      max_position_pct: parseFloat($("ccfg-max-pos")?.value || "25"),
      fee_drag_warn_pct: parseFloat($("ccfg-fee-warn")?.value || "0.25"),
      cash_deploy_warn_pct: parseFloat($("ccfg-cash-deploy")?.value || "50"),
      rsi_overbought: parseFloat($("ccfg-rsi-ob")?.value || "70"),
      rsi_oversold: parseFloat($("ccfg-rsi-os")?.value || "30"),
      llm_provider: $("ccfg-llm-provider")?.value || "openrouter",
      llm_model: ($("ccfg-llm-model")?.value || "deepseek/deepseek-chat").trim(),
    };
    const res = await fetch("/api/coach/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not save Coach settings");
    if (state.data) state.data.coach_config = data.config;
    showSettingsToast("Coach settings saved", true);
    scheduleEstimate();
    if (state.coachExplainOpen) fetchChartExplain();
    fetchPortfolioDebrief();
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

const LLM_PRESETS = {
  openrouter: { provider: "openrouter", model: "deepseek/deepseek-chat", base_url: "" },
  ollama: { provider: "local", model: "qwen2.5:7b", base_url: "http://127.0.0.1:11434/v1" },
  lmstudio: { provider: "local", model: "local-model", base_url: "http://127.0.0.1:1234/v1" },
  llamacpp: { provider: "local", model: "local-model", base_url: "http://127.0.0.1:8080/v1" },
};

document.querySelectorAll("[data-llm-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const p = LLM_PRESETS[btn.dataset.llmPreset];
    if (!p) return;
    if ($("ccfg-llm-provider")) $("ccfg-llm-provider").value = p.provider;
    if ($("ccfg-llm-model")) $("ccfg-llm-model").value = p.model;
    if ($("ccfg-base-url")) $("ccfg-base-url").value = p.base_url;
    const keyLbl = $("ccfg-api-key-label");
    if (keyLbl) {
      keyLbl.textContent = p.provider === "local" ? "API Key (optional for local)" : "API Key (write-only)";
    }
    showSettingsToast(`Loaded ${btn.textContent.trim()} preset — click Save Connection to apply`, true);
  });
});

$("ccfg-discover-local")?.addEventListener("click", async () => {
  const box = $("ccfg-discover-box");
  const btn = $("ccfg-discover-local");
  if (!box) return;
  if (btn) btn.disabled = true;
  box.classList.remove("hidden");
  box.innerHTML = `<div class="s-sub">Probing local OpenAI-compatible servers…</div>`;
  try {
    const res = await fetch("/api/settings/coach/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: ($("ccfg-base-url")?.value || "").trim() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Discovery failed");
    const servers = data.servers || [];
    if (!servers.length) {
      box.innerHTML = `<div class="s-sub">No servers checked.</div>`;
      return;
    }
    box.innerHTML = servers
      .map((s) => {
        const status = s.reachable
          ? `<span class="s-pill ok">Reachable</span>`
          : `<span class="s-pill off">Offline</span>`;
        const modelsHtml = !s.reachable
          ? `<span class="s-sub code-mono">${escapeHtml(s.base_url)}</span>`
          : (s.models && s.models.length
              ? `<div class="llm-model-chips">${s.models
                  .slice(0, 12)
                  .map(
                    (m) =>
                      `<button type="button" class="btn-mini" data-pick-model="${escapeHtml(m)}" data-pick-url="${escapeHtml(s.base_url)}">${escapeHtml(m)}</button>`
                  )
                  .join("")}</div>`
              : `<span class="s-sub">Running at <code>${escapeHtml(s.base_url)}</code> — no models pulled yet.</span>`);
        return `<div class="llm-srv-row"><div><b>${escapeHtml(s.name)}</b> ${status}</div>${modelsHtml}</div>`;
      })
      .join("");
    box.querySelectorAll("[data-pick-model]").forEach((mBtn) => {
      mBtn.addEventListener("click", () => {
        if ($("ccfg-llm-provider")) $("ccfg-llm-provider").value = "local";
        if ($("ccfg-base-url")) $("ccfg-base-url").value = mBtn.dataset.pickUrl || "";
        if ($("ccfg-llm-model")) $("ccfg-llm-model").value = mBtn.dataset.pickModel || "";
        showSettingsToast(`Selected ${mBtn.dataset.pickModel} — click Save Connection to apply`, true);
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="s-sub" style="color:var(--down);">${escapeHtml(err.message)}</div>`;
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("ccfg-save-key")?.addEventListener("click", async () => {
  const keyInput = $("ccfg-api-key");
  const urlInput = $("ccfg-base-url");
  try {
    // Also persist provider/model so switching between OpenRouter & Local is one click
    const cfgRes = await fetch("/api/coach/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        llm_provider: $("ccfg-llm-provider")?.value || "openrouter",
        llm_model: ($("ccfg-llm-model")?.value || "deepseek/deepseek-chat").trim(),
      }),
    });
    const cfgData = await cfgRes.json();
    if (!cfgRes.ok) throw new Error(cfgData.error || "Could not save provider/model");
    if (state.data) state.data.coach_config = cfgData.config;
    updateCoachModelLabel();

    const res = await fetch("/api/settings/coach/key", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        api_key: (keyInput?.value || "").trim(),
        base_url: (urlInput?.value || "").trim(),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not save key");
    if (keyInput) keyInput.value = "";
    showSettingsToast("LLM connection saved (mode 0600)", true);
    await fetchSettingsStatus();
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

$("ccfg-clear-key")?.addEventListener("click", async () => {
  try {
    const res = await fetch("/api/settings/coach/key", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clear_api_key: true }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not clear key");
    showSettingsToast("Coach API key removed", true);
    await fetchSettingsStatus();
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

$("ccfg-probe-llm")?.addEventListener("click", async () => {
  const resEl = $("ccfg-probe-result");
  const btn = $("ccfg-probe-llm");
  if (btn) btn.disabled = true;
  if (resEl) resEl.textContent = "Testing…";
  try {
    const res = await fetch("/api/settings/coach/probe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Probe failed");
    if (resEl) resEl.textContent = `OK · ${data.model}`;
    showSettingsToast(`Connected to ${data.provider} (${data.model})`, true);
  } catch (err) {
    if (resEl) resEl.textContent = "Failed";
    showSettingsToast(err.message, false);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("mcp-config-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await fetch("/api/settings/mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "update_config",
        public_host: $("mcp-public-host-input").value.trim(),
        rate_limit_per_min: parseInt($("mcp-rate-limit-input").value || "60", 10),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Save failed");
    showSettingsToast("MCP settings saved and service restarted", true);
    await fetchSettingsStatus();
  } catch (err) {
    showSettingsToast(err.message, false);
  }
});

$("s-btn-reset").addEventListener("click", async () => {
  const cash = parseFloat($("s-reset-cash").value || "100000");
  if (!confirm(`Reset paper trading account to ₹${cash.toLocaleString("en-IN")}? This clears holdings and trade history.`)) {
    return;
  }
  const res = await fetch("/api/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cash }),
  });
  const data = await res.json();
  if (!res.ok) {
    showSettingsToast(data.error || "Reset failed", false);
    return;
  }
  showSettingsToast(`Paper account reset to ${fmtINR(data.cash)}`, true);
  await fetchState();
  await fetchSettingsStatus();
});

$("btn-reset").addEventListener("click", async () => {
  const cash = parseFloat($("reset-cash").value || "100000");
  if (!confirm(`Reset paper trading account to ₹${cash.toLocaleString("en-IN")}? This clears holdings and trade history.`)) {
    return;
  }
  const res = await fetch("/api/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cash }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Reset failed", false);
    return;
  }
  showToast(`Paper account reset to ${fmtINR(data.cash)}`, true);
  await fetchState();
});

const restoreInput = $("restore-file");
if (restoreInput) {
  restoreInput.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const json = JSON.parse(text);
      if (!confirm(`Restore ledger from "${file.name}"? This replaces your current paper portfolio.`)) {
        return;
      }
      const res = await fetch("/api/backup/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(json),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Restore failed");
      showToast(`Backup restored (${data.trades} trades)`, true);
      await fetchState();
    } catch (err) {
      showToast(err.message || "Invalid backup JSON", false);
    } finally {
      restoreInput.value = "";
    }
  });
}

// 4-step First-Run Setup Wizard (also re-openable from Profile menu)
const WIZ_INSTRUMENTS = [
  { sym: "NSE:NIFTYBEES", label: "NIFTYBEES", kind: "ETF · Nifty 50" },
  { sym: "NSE:JUNIORBEES", label: "JUNIORBEES", kind: "ETF · Next 50" },
  { sym: "NSE:GOLDBEES", label: "GOLDBEES", kind: "ETF · Gold" },
  { sym: "NSE:HDFCBANK", label: "HDFCBANK", kind: "Banking" },
  { sym: "NSE:ICICIBANK", label: "ICICIBANK", kind: "Banking" },
  { sym: "NSE:INFY", label: "INFY", kind: "IT" },
  { sym: "NSE:TCS", label: "TCS", kind: "IT" },
  { sym: "NSE:RELIANCE", label: "RELIANCE", kind: "Energy / Retail" },
  { sym: "NSE:SBIN", label: "SBIN", kind: "PSU Bank" },
  { sym: "NSE:TATAMOTORS", label: "TATAMOTORS", kind: "Auto" },
];
const WIZ_PRESETS = {
  beginner: ["NSE:NIFTYBEES", "NSE:JUNIORBEES", "NSE:GOLDBEES", "NSE:HDFCBANK", "NSE:INFY"],
  intermediate: ["NSE:NIFTYBEES", "NSE:JUNIORBEES", "NSE:GOLDBEES", "NSE:HDFCBANK", "NSE:ICICIBANK", "NSE:INFY", "NSE:TCS", "NSE:RELIANCE"],
  experienced: ["NSE:NIFTYBEES", "NSE:HDFCBANK", "NSE:ICICIBANK", "NSE:INFY", "NSE:TCS", "NSE:RELIANCE", "NSE:SBIN", "NSE:TATAMOTORS"],
};

const wizModal = $("welcome-modal");
const wizState = {
  step: 1,
  exp: "beginner",
  cash: 100000,
  selected: new Set(WIZ_PRESETS.beginner),
  authMode: "none",
  doctorLoaded: false,
};

function renderWizChips() {
  const wrap = $("wiz-inst-chips");
  if (!wrap) return;
  wrap.innerHTML = "";
  WIZ_INSTRUMENTS.forEach((item) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `wiz-chip${wizState.selected.has(item.sym) ? " active" : ""}`;
    btn.textContent = `${item.label} · ${item.kind}`;
    btn.addEventListener("click", () => {
      if (wizState.selected.has(item.sym)) wizState.selected.delete(item.sym);
      else wizState.selected.add(item.sym);
      renderWizChips();
    });
    wrap.appendChild(btn);
  });
}

async function runWizDoctor() {
  const list = $("wiz-hc-list");
  if (!list) return;
  list.innerHTML = `<div class="wiz-hc-loading">Checking Kite CLI, market data feed, Python &amp; storage…</div>`;
  try {
    const res = await fetch("/api/doctor");
    const data = await res.json();
    const checks = Array.isArray(data.checks) ? data.checks : [];
    list.innerHTML = "";
    checks.forEach((c) => {
      const cls = c.status === "OK" ? "ok" : c.status === "WARN" ? "warn" : "fail";
      const row = document.createElement("div");
      row.className = "wiz-hc-item";
      row.innerHTML = `
        <span class="wiz-hc-badge ${cls}">${escapeHtml(c.status)}</span>
        <div>
          <div><strong>${escapeHtml(c.name)}</strong> — ${escapeHtml(c.detail)}</div>
          ${c.fix ? `<div class="wiz-hc-fix">→ ${escapeHtml(c.fix)}</div>` : ""}
        </div>`;
      list.appendChild(row);
    });
    wizState.doctorLoaded = true;
  } catch (err) {
    list.innerHTML = `<div class="wiz-hc-item"><span class="wiz-hc-badge fail">FAIL</span><div>Could not run diagnostics: ${escapeHtml(err.message)}</div></div>`;
  }
}

function setWizStep(step) {
  wizState.step = Math.max(1, Math.min(4, step));
  document.querySelectorAll(".wiz-pane").forEach((p) => {
    p.classList.toggle("hidden", Number(p.dataset.pane) !== wizState.step);
  });
  document.querySelectorAll(".wiz-step").forEach((s) => {
    const n = Number(s.dataset.step);
    s.classList.toggle("active", n === wizState.step);
    s.classList.toggle("done", n < wizState.step);
  });
  if ($("wiz-back")) $("wiz-back").style.visibility = wizState.step === 1 ? "hidden" : "visible";
  if ($("wiz-step-count")) $("wiz-step-count").textContent = `Step ${wizState.step} of 4`;
  if ($("wiz-next")) $("wiz-next").textContent = wizState.step === 4 ? "Finish Setup ✓" : "Next →";
  if ($("wiz-error")) $("wiz-error").classList.add("hidden");
  if (wizState.step === 3 && !wizState.doctorLoaded) runWizDoctor();
}

function openWizard() {
  if (!wizModal) return;
  const prof = state.data?.profile || {};
  if ($("wiz-name") && prof.name) $("wiz-name").value = prof.name;
  wizState.exp = prof.experience || "beginner";
  wizState.cash = Number(state.data?.summary?.starting_cash || 100000);
  if ($("wiz-custom-cash")) $("wiz-custom-cash").value = "";
  document.querySelectorAll("#wiz-exp-grid .wiz-exp-card").forEach((b) => {
    b.classList.toggle("active", b.dataset.exp === wizState.exp);
  });
  document.querySelectorAll(".welcome-cash-btn").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.cash) === wizState.cash);
  });
  wizState.selected = new Set(WIZ_PRESETS[wizState.exp] || WIZ_PRESETS.beginner);
  wizState.doctorLoaded = false;
  renderWizChips();
  setWizStep(1);
  wizModal.classList.remove("hidden");
  activateModalFocus(wizModal);
}

function maybeShowWelcome() {
  if (!wizModal || !state.data) return;
  let seen = false;
  try { seen = localStorage.getItem("paper_kite_onboarded") === "1"; } catch {}
  const alreadyOnboarded = Boolean(state.data.profile?.onboarded);
  if (seen || alreadyOnboarded || (state.data.trades && state.data.trades.length > 0)) return;
  openWizard();
}

function closeWizard() {
  try { localStorage.setItem("paper_kite_onboarded", "1"); } catch {}
  if (wizModal) {
    wizModal.classList.add("hidden");
    restoreModalFocus(wizModal);
  }
}

function showWizError(msg) {
  const el = $("wiz-error");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast error";
  el.classList.remove("hidden");
}

document.querySelectorAll(".wiz-step").forEach((btn) => {
  btn.addEventListener("click", () => setWizStep(Number(btn.dataset.step)));
});
document.querySelectorAll("#wiz-exp-grid .wiz-exp-card").forEach((btn) => {
  btn.addEventListener("click", () => {
    wizState.exp = btn.dataset.exp || "beginner";
    document.querySelectorAll("#wiz-exp-grid .wiz-exp-card").forEach((b) => b.classList.toggle("active", b === btn));
    wizState.selected = new Set(WIZ_PRESETS[wizState.exp] || WIZ_PRESETS.beginner);
    renderWizChips();
  });
});
document.querySelectorAll(".welcome-cash-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    wizState.cash = Number(btn.dataset.cash || 100000);
    if ($("wiz-custom-cash")) $("wiz-custom-cash").value = "";
    document.querySelectorAll(".welcome-cash-btn").forEach((b) => b.classList.toggle("active", b === btn));
  });
});
document.querySelectorAll("#wiz-auth-toggle .wiz-exp-card").forEach((btn) => {
  btn.addEventListener("click", () => {
    wizState.authMode = btn.dataset.auth || "none";
    document.querySelectorAll("#wiz-auth-toggle .wiz-exp-card").forEach((b) => b.classList.toggle("active", b === btn));
    if ($("wiz-pw-fields")) $("wiz-pw-fields").classList.toggle("hidden", wizState.authMode !== "password");
  });
});
if ($("wiz-recheck")) $("wiz-recheck").addEventListener("click", runWizDoctor);
if ($("wiz-close")) $("wiz-close").addEventListener("click", closeWizard);
if ($("wiz-back")) $("wiz-back").addEventListener("click", () => setWizStep(wizState.step - 1));
const pmWizard = $("pm-wizard");
if (pmWizard) {
  pmWizard.addEventListener("click", () => {
    closeProfileMenu();
    openWizard();
  });
}
if ($("wiz-next")) {
  $("wiz-next").addEventListener("click", async () => {
    if (wizState.step < 4) {
      setWizStep(wizState.step + 1);
      return;
    }
    const name = ($("wiz-name")?.value || "").trim() || "Trader";
    const customCashRaw = parseFloat($("wiz-custom-cash")?.value || "");
    const startingCash = !Number.isNaN(customCashRaw) && customCashRaw >= 1000 ? customCashRaw : wizState.cash;
    const enablePw = wizState.authMode === "password";
    const username = ($("wiz-username")?.value || name).trim();
    const pw = $("wiz-password")?.value || "";
    const pw2 = $("wiz-password2")?.value || "";
    if (enablePw) {
      if (pw.length < 6) { showWizError("Password must be at least 6 characters."); return; }
      if (pw !== pw2) { showWizError("Passwords do not match."); return; }
    }
    try {
      const res = await fetch("/api/setup/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          experience: wizState.exp,
          starting_cash: startingCash,
          watchlist: Array.from(wizState.selected),
          enable_password: enablePw,
          username,
          password: pw,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Setup failed");
      applyHints(wizState.exp !== "experienced");
      closeWizard();
      await fetchProfile();
      await fetchState();
      showToast(
        data.auth_updated
          ? `Setup complete! Password login enabled for ${username}.`
          : `Welcome, ${name}! Ready to paper trade.`,
        true
      );
    } catch (err) {
      showWizError(err.message || "Could not save setup");
    }
  });
}

// Boot
(async function boot() {
  setMobileView("overview");
  initChart();
  fetchProfile();
  if (location.hash.startsWith("#settings")) {
    openSettingsModal(location.hash.split("/")[1] || "general", false);
  }
  await fetchState();
  maybeShowWelcome();
  await loadCandles();
  setInterval(fetchState, 15000);
})();
