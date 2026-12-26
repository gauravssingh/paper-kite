const state = {
  data: null,
  activeSymbol: "NSE:NIFTYBEES",
  interval: "day",
  side: "BUY",
  chart: null,
  candleSeries: null,
  volumeSeries: null,
  estTimer: null,
};

const $ = (id) => document.getElementById(id);

function isMobileLayout() {
  return window.matchMedia("(max-width: 768px)").matches;
}

function setMobileView(view) {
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
  state.candleSeries = state.chart.addCandlestickSeries({
    upColor: "#10b981",
    downColor: "#ef4444",
    borderUpColor: "#10b981",
    borderDownColor: "#ef4444",
    wickUpColor: "#10b981",
    wickDownColor: "#ef4444",
  });
  state.volumeSeries = state.chart.addHistogramSeries({
    priceFormat: { type: "volume" },
    priceScaleId: "",
  });
  state.volumeSeries.priceScale().applyOptions({
    scaleMargins: { top: 0.82, bottom: 0 },
  });

  new ResizeObserver(() => {
    if (state.chart) {
      state.chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
    }
  }).observe(el);
}

async function loadCandles() {
  if (!state.chart) return;
  try {
    const res = await fetch(`/api/candles?symbol=${encodeURIComponent(state.activeSymbol)}&interval=${state.interval}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to load candles");
    const candles = data.candles || [];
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
    state.chart.timeScale().fitContent();
  } catch (err) {
    console.error("Candles error:", err);
  }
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
  const trades = state.data.trades;
  $("t-count").textContent = trades.length;
  const tbody = $("history-tbody");
  if (!trades.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted" style="padding:16px;text-align:center;">No simulated trades yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = trades
    .map((t) => {
      const sideCls = t.side === "BUY" ? "pos" : "neg";
      const real = t.side === "SELL" ? `<span class="${clsSign(t.realized_pnl)}">${fmtINR(t.realized_pnl, true)}</span>` : "—";
      return `
        <tr>
          <td class="muted">${t.id}</td>
          <td class="mono muted">${t.timestamp.replace("T", " ").slice(0, 19)}</td>
          <td class="${sideCls}"><b>${t.side}</b></td>
          <td>${t.symbol}</td>
          <td class="num">${t.qty}</td>
          <td class="num">${Number(t.price).toFixed(2)}</td>
          <td class="num">${Number(t.charges).toFixed(2)}</td>
          <td class="num">${real}</td>
          <td class="muted">${t.note || ""}</td>
        </tr>`;
    })
    .join("");
}

function updateTicketStatic() {
  const btn = $("btn-submit");
  btn.textContent = `Paper ${state.side} ${state.activeSymbol}`;
  btn.className = `btn-submit ${state.side === "BUY" ? "buy" : "sell"}`;
  $("est-total-label").textContent = state.side === "BUY" ? "Total Debit" : "Net Proceeds";
  if (state.data) {
    $("est-cash").textContent = fmtINR(state.data.summary.cash);
    $("est-owned").textContent = getOwnedQty(state.activeSymbol);
  }
}

function scheduleEstimate() {
  clearTimeout(state.estTimer);
  state.estTimer = setTimeout(fetchEstimate, 180);
}

async function fetchEstimate() {
  const qty = parseInt($("order-qty").value || "0", 10);
  const price = parseFloat($("order-price").value || "0");
  if (!qty || qty <= 0 || !price || price <= 0) {
    $("est-gross").textContent = "₹0.00";
    $("est-charges").textContent = "₹0.00";
    $("est-total").textContent = "₹0.00";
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
  } catch {
    $("est-charges").textContent = "—";
  }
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

async function fetchState() {
  const res = await fetch("/api/state");
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Failed to load state");
  state.data = data;
  if (!data.watchlist.some((w) => w.symbol === state.activeSymbol) && data.watchlist.length) {
    state.activeSymbol = data.watchlist[0].symbol;
  }
  renderTopMetrics();
  renderWatchlist();
  renderActiveHeader();
  renderHoldings();
  renderHistory();
  updateTicketStatic();
  scheduleEstimate();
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
  const isLimit = e.target.value === "LIMIT";
  $("order-price").disabled = !isLimit;
  const q = getActiveQuote();
  if (!isLimit && q) $("order-price").value = q.ltp.toFixed(2);
  scheduleEstimate();
});
$("order-qty").addEventListener("input", scheduleEstimate);
$("order-price").addEventListener("input", scheduleEstimate);

$("btn-submit").addEventListener("click", async () => {
  const btn = $("btn-submit");
  btn.disabled = true;
  try {
    const qty = parseInt($("order-qty").value || "0", 10);
    const isLimit = $("order-type").value === "LIMIT";
    const payload = {
      symbol: state.activeSymbol,
      side: state.side,
      qty,
      note: $("order-note").value.trim(),
    };
    if (isLimit) payload.price = parseFloat($("order-price").value);
    const res = await fetch("/api/order", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Order failed");
    const t = data.trade;
    showToast(`${t.side} ${t.qty} x ${t.symbol} @ ${fmtINR(t.price)} (charges ${fmtINR(t.charges)})`, true);
    $("order-note").value = "";
    await fetchState();
  } catch (err) {
    showToast(err.message, false);
  } finally {
    btn.disabled = false;
  }
});

$("add-symbol-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("symbol-input");
  const sym = input.value.trim();
  if (!sym) return;
  try {
    const res = await fetch("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "add", symbol: sym }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not add symbol");
    input.value = "";
    await fetchState();
    await selectSymbol(data.symbol);
  } catch (err) {
    showToast(err.message, false);
  }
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
  });
});

$("btn-refresh").addEventListener("click", async () => {
  await fetchState();
  await loadCandles();
});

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
    profileMenu.classList.add("hidden");
    profileBtn.setAttribute("aria-expanded", "false");
  }
});

function toggleTheme() {
  const html = document.documentElement;
  const next = html.getAttribute("data-theme") === "light" ? "dark" : "light";
  html.setAttribute("data-theme", next);
  const themeMeta = document.querySelector('meta[name="theme-color"]');
  if (themeMeta) themeMeta.setAttribute("content", next === "light" ? "#ffffff" : "#111621");
  $("btn-theme").textContent = next === "light" ? "☾" : "☀";
  const pmThemeLabel = $("pm-theme-label");
  const pmThemeState = $("pm-theme-state");
  if (pmThemeLabel) pmThemeLabel.textContent = next === "light" ? "☾ Dark Mode" : "☀ Light Mode";
  if (pmThemeState) pmThemeState.textContent = next === "light" ? "Light" : "Dark";
  if (state.chart) {
    const isLight = next === "light";
    state.chart.applyOptions({
      layout: { textColor: isLight ? "#475569" : "#94a3b8" },
      grid: {
        vertLines: { color: isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)" },
        horzLines: { color: isLight ? "rgba(15,23,42,0.06)" : "rgba(148,163,184,0.08)" },
      },
      rightPriceScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
      timeScale: { borderColor: isLight ? "#e2e8f0" : "#232c3f" },
    });
  }
}
$("btn-theme").addEventListener("click", toggleTheme);
const pmTheme = $("pm-theme");
if (pmTheme) pmTheme.addEventListener("click", toggleTheme);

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
  await fetchState();
  maybeShowWelcome();
  await loadCandles();
  setInterval(fetchState, 15000);
})();
