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
  activeInds: new Set(["markers"]),
  tagFilter: "",
  estTimer: null,
  coachExplainOpen: false,
  coachCheckSeq: 0,
  coachChatMessages: [],
};

const $ = (id) => document.getElementById(id);

function isMobileLayout() {
  return window.matchMedia("(max-width: 768px)").matches;
}

function setMobileView(view) {
  if (document.body.getAttribute("data-page") === "settings") {
    closeSettingsModal();
  }
  document.body.setAttribute("data-mobile-view", view);
  document.querySelectorAll(".mnav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  if (view === "chart" && state.chart) {
    requestAnimationFrame(() => {
      const el = $("chart-container");
      if (el && el.clientWidth > 0 && el.clientHeight > 0) {
        state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
        state.chart.timeScale().fitContent();
      }
    });
  }
  if (isMobileLayout()) {
    const ws = document.querySelector(".workspace");
    if (ws) ws.scrollTop = 0;
    window.scrollTo({ top: 0, behavior: "instant" });
  }
}

function fmtINR(v, signed = false) {
  const n = Number(v || 0);
  const abs = Math.abs(n).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n < 0) return `-₹${abs}`;
  if (signed && n > 0) return `+₹${abs}`;
  return `₹${abs}`;
}

function clsSign(v) {
  return Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "";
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

function initChart() {
  const el = $("chart-container");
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

  new ResizeObserver(() => {
    if (state.chart) {
      state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
    }
  }).observe(el);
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
  if (!state.chart) return;
  try {
    const res = await fetch(`/api/candles?symbol=${encodeURIComponent(state.activeSymbol)}&interval=${state.interval}`);
    const data = await res.json();
    if (!res.ok) {
      if (data?.auth_expired) {
        renderKiteBanner({
          ok: false,
          auth_expired: true,
          message: data.error || "Kite session expired",
          reauth_cmd: data.reauth_cmd || "kite auth login",
        });
      }
      throw new Error(data.error || "Failed to load candles");
    }
    const candles = data.candles || [];
    state.lastCandles = candles;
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
    if (state.coachExplainOpen) fetchChartExplain();
  } catch (err) {
    console.error("Candles error:", err);
  }
}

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
  const snaps = state.data.snapshots || [];
  if (!snaps.length) return;
  const isLight = document.documentElement.getAttribute("data-theme") === "light";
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
        <td class="muted">${o.id}</td>
        <td><span class="tag-chip">${escapeHtml(o.order_type)}</span></td>
        <td class="${o.side === "BUY" ? "pos" : "neg"}"><b>${escapeHtml(o.side)}</b></td>
        <td><b>${escapeHtml(o.symbol)}</b></td>
        <td class="num">${o.qty}</td>
        <td class="num">${Number(o.price).toFixed(2)}</td>
        <td class="num">${o.ltp ? Number(o.ltp).toFixed(2) : "—"}</td>
        <td>${o.tag ? `<span class="tag-chip">${escapeHtml(o.tag)}</span>` : "—"}</td>
        <td class="num"><button class="btn-mini" data-cancel-pending="${o.id}">Cancel</button></td>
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

  // Compact topbar metrics
  const pBadge = $("provider-badge");
  const prov = state.data.provider;
  if (pBadge && prov) {
    pBadge.textContent = prov.label || prov.name || "Data";
    pBadge.className = `badge-provider ${prov.delayed ? "delayed" : "live"}`;
  }
  $("m-equity").textContent = fmtINR(s.total_equity);
  $("m-cash").textContent = fmtINR(s.cash);
  const u = $("m-unrealized");
  u.textContent = fmtINR(s.unrealized_pnl, true);
  u.className = `value mono ${clsSign(s.unrealized_pnl)}`;
  const r = $("m-realized");
  r.textContent = fmtINR(s.realized_pnl, true);
  r.className = `value mono ${clsSign(s.realized_pnl)}`;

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
            <span class="mono"><b>${row.label}</b></span>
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
    row.innerHTML = `
      <div>
        <div class="wl-sym">${ts}</div>
        <div class="wl-ex">${ex}</div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        <div class="wl-right mono">
          <div class="wl-price">${item.ltp ? item.ltp.toLocaleString("en-IN", { minimumFractionDigits: 2 }) : "—"}</div>
          <div class="wl-chg ${clsSign(item.change)}">${item.change >= 0 ? "+" : ""}${item.change_pct.toFixed(2)}%</div>
        </div>
        <button class="wl-del" title="Remove">×</button>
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
    row.addEventListener("click", () => selectSymbol(item.symbol));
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
  $("s-time").textContent = q.last_trade_time ? `Last trade: ${q.last_trade_time}` : "";

  if ($("order-type").value === "MARKET") {
    $("order-price").value = q.ltp.toFixed(2);
  }
}

function renderHoldings() {
  const holdings = state.data.holdings;
  const eq = Number(state.data.summary.total_equity) || 0;
  $("h-count").textContent = holdings.length;
  const tbody = $("holdings-tbody");
  if (!holdings.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted" style="padding:16px;text-align:center;">No open paper holdings yet. Place a simulated BUY on the right.</td></tr>`;
    return;
  }
  const rowsHtml = holdings
    .map((h) => {
      const wt = eq > 0 ? (Number(h.current_value) / eq) * 100 : 0;
      const cls = clsSign(h.pnl);
      return `
      <tr>
        <td><b>${h.symbol}</b></td>
        <td>
          <div class="weight-cell mono">
            <div class="weight-bar"><div class="weight-fill" style="width:${Math.min(100, wt).toFixed(1)}%"></div></div>
            <span class="muted">${wt.toFixed(1)}%</span>
          </div>
        </td>
        <td class="num">${h.qty}</td>
        <td class="num">${h.avg_price.toFixed(2)}</td>
        <td class="num">${h.ltp.toFixed(2)}</td>
        <td class="num">${fmtINR(h.invested)}</td>
        <td class="num">${fmtINR(h.current_value)}</td>
        <td class="num"><span class="pnl-pill ${cls}">${fmtINR(h.pnl, true)} (${h.pnl_pct >= 0 ? "+" : ""}${h.pnl_pct.toFixed(2)}%)</span></td>
        <td class="num"><button class="btn-mini" data-sell="${h.symbol}" data-qty="${h.qty}">Sell</button></td>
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
      <td class="num"><span class="pnl-pill ${totCls}">${fmtINR(s.unrealized_pnl, true)} (${totPct >= 0 ? "+" : ""}${totPct.toFixed(2)}%)</span></td>
      <td></td>
    </tr>`;
  tbody.querySelectorAll("[data-sell]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectSymbol(btn.dataset.sell);
      setSide("SELL");
      $("order-qty").value = btn.dataset.qty;
      scheduleEstimate();
      if (isMobileLayout()) setMobileView("trade");
    });
  });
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

  const trades = state.tagFilter ? allTrades.filter((t) => t.tag === state.tagFilter) : allTrades;
  const tbody = $("history-tbody");
  if (!trades.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted" style="padding:16px;text-align:center;">${state.tagFilter ? "No trades match this tag." : "No simulated trades yet."}</td></tr>`;
    return;
  }
  tbody.innerHTML = trades
    .map((t) => {
      const sideCls = t.side === "BUY" ? "pos" : "neg";
      const real = t.side === "SELL" ? `<span class="${clsSign(t.realized_pnl)}">${fmtINR(t.realized_pnl, true)}</span>` : "—";
      const tagHtml = t.tag ? `<span class="tag-chip">${escapeHtml(t.tag)}</span>` : "—";
      return `
        <tr>
          <td class="muted">${t.id}</td>
          <td class="mono muted">${t.timestamp.replace("T", " ").slice(0, 19)}</td>
          <td class="${sideCls}"><b>${t.side}</b></td>
          <td>${escapeHtml(t.symbol)}</td>
          <td class="num">${t.qty}</td>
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
  const card = $("chart-explain-card");
  if (!card) return;
  card.classList.remove("hidden");
  if ($("ce-takeaway")) $("ce-takeaway").textContent = "Analyzing candles…";
  try {
    const res = await fetch(
      `/api/coach/explain?symbol=${encodeURIComponent(state.activeSymbol)}&interval=${encodeURIComponent(state.interval)}`
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not explain chart");
    if ($("ce-trend")) $("ce-trend").textContent = data.trend || "—";
    if ($("ce-takeaway")) $("ce-takeaway").textContent = data.takeaway || "";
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
  const qty = parseInt($("order-qty").value || "0", 10);
  const price = parseFloat($("order-price").value || "0");
  const rEl = $("est-realized");
  if (!qty || qty <= 0 || !price || price <= 0) {
    $("est-gross").textContent = "₹0.00";
    $("est-charges").textContent = "₹0.00";
    $("est-total").textContent = "₹0.00";
    if (rEl) rEl.textContent = "—";
    return;
  }
  const gross = qty * price;
  $("est-gross").textContent = fmtINR(gross);
  try {
    const res = await fetch("/api/charges", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: state.activeSymbol, side: state.side, qty, price }),
    });
    const data = await res.json();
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
    titleEl.textContent = "Kite session expired";
    msgEl.innerHTML = `Live quotes are paused. Run <code>${cmd}</code> in your terminal, then retry.`;
    copyBtn.classList.remove("hidden");
  } else {
    titleEl.textContent = "Kite data unavailable";
    msgEl.textContent = kiteStatus.message || "Could not fetch live market quotes from kite CLI.";
    copyBtn.classList.add("hidden");
  }
  banner.classList.remove("hidden");
}

async function fetchState() {
  const res = await fetch("/api/state");
  const data = await res.json();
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
  const needsPrice = e.target.value !== "MARKET";
  $("order-price").disabled = !needsPrice;
  const q = getActiveQuote();
  if (!needsPrice && q) $("order-price").value = q.ltp.toFixed(2);
  updateTicketStatic();
  scheduleEstimate();
});
$("order-qty").addEventListener("input", scheduleEstimate);
$("order-price").addEventListener("input", scheduleEstimate);
if ($("order-tag")) $("order-tag").addEventListener("input", scheduleEstimate);
if ($("order-note")) $("order-note").addEventListener("input", scheduleEstimate);

const btnExplainChart = $("btn-explain-chart");
if (btnExplainChart) {
  btnExplainChart.addEventListener("click", () => {
    state.coachExplainOpen = !state.coachExplainOpen;
    btnExplainChart.classList.toggle("active", state.coachExplainOpen);
    const card = $("chart-explain-card");
    if (state.coachExplainOpen) {
      fetchChartExplain();
    } else if (card) {
      card.classList.add("hidden");
    }
  });
}
const btnExplainClose = $("btn-explain-close");
if (btnExplainClose) {
  btnExplainClose.addEventListener("click", () => {
    state.coachExplainOpen = false;
    if (btnExplainChart) btnExplainChart.classList.remove("active");
    const card = $("chart-explain-card");
    if (card) card.classList.add("hidden");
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

function openCoachDrawer() {
  updateCoachModelLabel();
  $("coach-drawer")?.classList.remove("hidden");
  $("coach-drawer-backdrop")?.classList.remove("hidden");
  setTimeout(() => $("cdw-input")?.focus(), 80);
}

function closeCoachDrawer() {
  $("coach-drawer")?.classList.add("hidden");
  $("coach-drawer-backdrop")?.classList.add("hidden");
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

function renderCoachChatMessages() {
  const box = $("cdw-messages");
  if (!box) return;
  if (!state.coachChatMessages.length) {
    box.innerHTML = `<div class="cdw-empty">Ask about your portfolio, the active chart, or a trade idea. Uses your live paper-kite context (read-only).</div>`;
    return;
  }
  box.innerHTML = state.coachChatMessages
    .map((m, idx) => {
      const roleCls = m.error ? "error" : escapeHtml(m.role);
      const roleLabel = m.error ? "Error" : m.role === "user" ? "You" : `Coach${m.model ? ` · ${escapeHtml(m.model)}` : ""}`;
      const bodyHtml = m.role === "assistant" && !m.error
        ? `<div class="cdw-md">${renderMarkdownSafe(m.content || (m.streaming ? "…" : ""))}</div>`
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
  box.scrollTop = box.scrollHeight;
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
  renderCoachChatMessages();
  if (input) input.value = "";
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
    const decoder = new TextDecoder();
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
          renderCoachChatMessages();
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
$("cdw-input")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendCoachChat($("cdw-input")?.value || "");
  }
});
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

$("btn-submit").addEventListener("click", async () => {
  const btn = $("btn-submit");
  btn.disabled = true;
  try {
    const qty = parseInt($("order-qty").value || "0", 10);
    const otype = $("order-type").value;
    const payload = {
      symbol: state.activeSymbol,
      side: state.side,
      order_type: otype,
      qty,
      tag: ($("order-tag")?.value || "").trim(),
      note: $("order-note").value.trim(),
    };
    if (otype !== "MARKET") payload.price = parseFloat($("order-price").value);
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
      showToast(`${t.side} ${t.qty} x ${t.symbol} @ ${fmtINR(t.price)} (charges ${fmtINR(t.charges)})`, true);
    }
    $("order-note").value = "";
    if ($("order-tag")) $("order-tag").value = "";
    await fetchState();
  } catch (err) {
    showToast(err.message, false);
  } finally {
    btn.disabled = false;
  }
});

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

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

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    document.querySelectorAll(".tab-body").forEach((b) => b.classList.add("hidden"));
    $(`tab-${tab.dataset.tab}`).classList.remove("hidden");
    if (tab.dataset.tab === "account") {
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
  });
});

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

const guideModal = $("guide-modal");
$("btn-guide").addEventListener("click", () => guideModal.classList.remove("hidden"));
$("guide-close").addEventListener("click", () => guideModal.classList.add("hidden"));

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
          <div style="font-weight:600;font-size:12.5px;">${c.name}</div>
          <div class="s-sub code-mono" style="font-size:10.5px;word-break:break-all;">${c.path}</div>
        </div>
        <span class="s-pill ${c.registered ? "ok" : "off"}">${c.registered ? `Registered (${c.transport})` : "Not added"}</span>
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
    b.classList.toggle("active", b.dataset.stab === safeTab);
  });
  document.querySelectorAll(".stab-pane").forEach((p) => {
    p.classList.toggle("hidden", p.id !== `stab-${safeTab}`);
  });
  if (updateHash) {
    history.replaceState(null, "", `#settings/${safeTab}`);
  }
}

const btnSettings = $("btn-settings");
const pmSettings = $("pm-settings");
if (btnSettings) btnSettings.addEventListener("click", () => openSettingsModal("general"));
if (pmSettings) pmSettings.addEventListener("click", () => openSettingsModal("mcp"));
$("settings-close").addEventListener("click", () => closeSettingsModal());
$("settings-refresh").addEventListener("click", fetchSettingsStatus);
document.querySelectorAll("#settings-tabs .stab").forEach((b) => {
  b.addEventListener("click", () => switchSettingsTab(b.dataset.stab));
});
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
        <span class="wiz-hc-badge ${cls}">${c.status}</span>
        <div>
          <div><strong>${c.name}</strong> — ${c.detail}</div>
          ${c.fix ? `<div class="wiz-hc-fix">→ ${c.fix}</div>` : ""}
        </div>`;
      list.appendChild(row);
    });
    wizState.doctorLoaded = true;
  } catch (err) {
    list.innerHTML = `<div class="wiz-hc-item"><span class="wiz-hc-badge fail">FAIL</span><div>Could not run diagnostics: ${err.message}</div></div>`;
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
  if (wizModal) wizModal.classList.add("hidden");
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
