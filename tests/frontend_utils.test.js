const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const utils = require("../web/utils.js");
const ROOT = path.resolve(__dirname, "..");

test("validateOrderQty accepts positive whole integers", () => {
  assert.deepEqual(utils.validateOrderQty("1"), { valid: true, qty: 1, original: "1", error: "" });
  assert.deepEqual(utils.validateOrderQty("10"), { valid: true, qty: 10, original: "10", error: "" });
  assert.deepEqual(utils.validateOrderQty(" 42 "), { valid: true, qty: 42, original: " 42 ", error: "" });
  assert.equal(utils.validateOrderQty(5).qty, 5);
});

test("validateOrderQty rejects zero, negative, fractional, empty, non-numeric, NaN, Infinity, and huge values", () => {
  const invalidCases = [
    "0",
    "-1",
    "-10",
    "1.5",
    "1.0",
    "0.5",
    "",
    "   ",
    "abc",
    "12abc",
    "NaN",
    "Infinity",
    "-Infinity",
    "1e309",
    "100000000",
    "999999999999999999",
    null,
    undefined,
    NaN,
    Infinity,
    -Infinity,
    1.5,
  ];
  for (const raw of invalidCases) {
    const res = utils.validateOrderQty(raw);
    assert.equal(res.valid, false, `Expected invalid for ${String(raw)}`);
    assert.equal(res.qty, null, `Expected null qty for ${String(raw)}`);
    assert.ok(res.error.length > 0, `Expected error message for ${String(raw)}`);
  }
});

test("escapeHtml neutralizes HTML and attribute injection payloads", () => {
  assert.equal(
    utils.escapeHtml(`<script>alert("x")</script>`),
    "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;"
  );
  assert.equal(utils.escapeHtml(`' onclick='evil()`), "&#39; onclick=&#39;evil()");
  assert.equal(utils.escapeHtml("A & B"), "A &amp; B");
  assert.equal(utils.escapeHtml(null), "");
});

test("fmtINR, clsSign, and pnlSignPrefix format values consistently", () => {
  assert.equal(utils.fmtINR(1234.5), "₹1,234.50");
  assert.equal(utils.fmtINR(1234.5, true), "+₹1,234.50");
  assert.equal(utils.fmtINR(-100), "-₹100.00");
  assert.equal(utils.fmtINR(NaN), "₹0.00");
  assert.equal(utils.clsSign(1), "pos");
  assert.equal(utils.clsSign(-1), "neg");
  assert.equal(utils.clsSign(0), "");
  assert.equal(utils.pnlSignPrefix(5), "▲ ");
  assert.equal(utils.pnlSignPrefix(-5), "▼ ");
  assert.equal(utils.pnlSignPrefix(0), "");
});

test("getProviderDisplay reflects backend metadata accurately", () => {
  assert.equal(utils.getProviderDisplay(null).text, "Provider unavailable");
  assert.equal(utils.getProviderDisplay({ name: "demo", label: "Demo Mode", delayed: true }).text, "Demo — Synthetic Data");
  assert.equal(utils.getProviderDisplay({ name: "yahoo", label: "Yahoo Finance", delayed: true }).text, "Yahoo Finance — Delayed");
  assert.equal(utils.getProviderDisplay({ name: "kite", label: "Kite", delayed: false, freshness: "live" }).text, "Kite — Live");
  assert.equal(utils.getProviderDisplay({ name: "kite", label: "Kite", available: false }).cls, "unavailable");
  assert.equal(utils.getProviderDisplay({ name: "yahoo", label: "Yahoo", freshness: "stale" }).cls, "stale");
});

test("getQuoteFreshness distinguishes loading, fresh, stale, and unavailable quotes", () => {
  assert.equal(utils.getQuoteFreshness(null, true).status, "loading");
  assert.equal(utils.getQuoteFreshness(null).status, "unavailable");
  assert.equal(utils.getQuoteFreshness({ ltp: 0 }).status, "unavailable");
  assert.equal(utils.getQuoteFreshness({ ltp: 100, stale: true, as_of: "2026-01-01" }).status, "stale");
  assert.equal(utils.getQuoteFreshness({ ltp: 100, delayed: true }).status, "stale");
  assert.equal(utils.getQuoteFreshness({ ltp: 100, last_trade_time: "15:29:59" }).status, "fresh");
});

test("Static frontend regressions: offline vendors, contrast, security, provider-neutral copy", () => {
  const html = fs.readFileSync(path.join(ROOT, "web/index.html"), "utf8");
  const js = fs.readFileSync(path.join(ROOT, "web/app.js"), "utf8");
  const css = fs.readFileSync(path.join(ROOT, "web/styles.css"), "utf8");

  // No external CDN script dependencies
  assert.ok(!/<script[^>]+src="https?:\/\//.test(html), "Found external CDN script tag in web/index.html");
  for (const f of [
    "web/vendor/lightweight-charts-5.4.0.standalone.production.js",
    "web/vendor/marked-12.0.2.min.js",
    "web/vendor/dompurify-3.2.4.min.js",
  ]) {
    assert.ok(fs.existsSync(path.join(ROOT, f)), `Missing vendored file: ${f}`);
  }

  // No parseInt on order-qty or acm-qty
  assert.ok(!/parseInt\(\$\("(?:order|acm)-qty"\)/.test(js), "Found parseInt on order/acm quantity input");

  // Provider-neutral order type label & deduplicated header metrics
  assert.ok(html.includes("Market (Current Provider Quote)"));
  assert.ok(!html.includes('id="top-metrics"'), "Duplicate top-metrics should be removed from header");

  // Light theme WCAG AA contrast tokens & reduced-motion
  assert.ok(css.includes("--muted: #475569;"));
  assert.ok(css.includes("--up: #047857;"));
  assert.ok(css.includes("prefers-reduced-motion: reduce"));

  // Key innerHTML sinks escaped
  assert.ok(!js.includes("<b>${row.label}</b>"));
  assert.ok(!js.includes(">${c.name}</div>"));
  assert.ok(!js.includes("Could not run diagnostics: ${err.message}"));

  // Accessibility semantics
  assert.ok(html.includes('role="combobox"'));
  assert.ok(html.includes('role="tablist" aria-label="Portfolio sections"'));
  assert.ok(html.includes('id="coach-drawer" role="dialog" aria-modal="true"'));
});
