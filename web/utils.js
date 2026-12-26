/* Shared pure utilities for Paper-Kite frontend and Node unit tests.
 * Exposed as window.PaperKiteUtils in the browser and module.exports in Node.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.PaperKiteUtils = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const MAX_ORDER_QTY = 10000000; // 1 crore shares cap for sanity in paper trading

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtINR(v, signed = false) {
    const n = Number(v || 0);
    if (!Number.isFinite(n)) return "₹0.00";
    const abs = Math.abs(n).toLocaleString("en-IN", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    if (n < 0) return `-₹${abs}`;
    if (signed && n > 0) return `+₹${abs}`;
    return `₹${abs}`;
  }

  function clsSign(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "";
    return n > 0 ? "pos" : n < 0 ? "neg" : "";
  }

  function pnlSignPrefix(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "▲ " : "▼ ";
  }

  /**
   * Strictly validate an order quantity input without silent truncation.
   * Uses Number() rather than parseInt() and rejects empty, non-numeric,
   * fractional, zero, negative, NaN, Infinity, and excessively large values.
   */
  function validateOrderQty(raw) {
    const original = raw == null ? "" : String(raw);
    const trimmed = original.trim();

    if (trimmed === "") {
      return { valid: false, qty: null, original, error: "Enter a quantity (whole number ≥ 1)." };
    }

    const num = Number(trimmed);
    if (!Number.isFinite(num)) {
      return { valid: false, qty: null, original, error: "Quantity must be a finite whole number." };
    }

    if (/[.eE]/.test(trimmed) && !Number.isInteger(num)) {
      return { valid: false, qty: null, original, error: "Fractional quantities are not allowed. Enter a whole number." };
    }

    if (trimmed.includes(".") || !/^[+-]?\d+$/.test(trimmed)) {
      if (trimmed.includes(".")) {
        return { valid: false, qty: null, original, error: "Fractional quantities are not allowed. Enter a whole number." };
      }
      return { valid: false, qty: null, original, error: "Enter digits only for quantity (whole number ≥ 1)." };
    }

    if (!Number.isInteger(num)) {
      return { valid: false, qty: null, original, error: "Quantity must be a whole number (no decimals)." };
    }

    if (num <= 0) {
      return { valid: false, qty: null, original, error: "Quantity must be at least 1." };
    }

    if (!Number.isSafeInteger(num) || num > MAX_ORDER_QTY) {
      return {
        valid: false,
        qty: null,
        original,
        error: `Quantity is too large (maximum ${MAX_ORDER_QTY.toLocaleString("en-IN")}).`,
      };
    }

    return { valid: true, qty: num, original, error: "" };
  }

  /**
   * Build a provider-neutral label and freshness descriptor strictly from
   * backend metadata rather than assuming freshness from provider name alone.
   */
  function getProviderDisplay(provider) {
    if (!provider || typeof provider !== "object") {
      return { text: "Provider unavailable", cls: "unavailable", title: "Market data provider status unavailable" };
    }
    const name = String(provider.name || "").toLowerCase();
    const label = String(provider.label || provider.name || "Provider");
    const status = String(provider.status || "").toLowerCase();

    if (status === "unavailable" || provider.available === false) {
      return { text: `${label} — Unavailable`, cls: "unavailable", title: provider.error || "Market data provider unavailable" };
    }

    if (provider.freshness === "stale") {
      return { text: `${label} — Stale`, cls: "stale", title: provider.error || "Quotes may be stale" };
    }

    if (provider.freshness === "unavailable") {
      return { text: `${label} — Quote unavailable`, cls: "unavailable", title: provider.error || "Quote unavailable" };
    }

    if (name === "demo") {
      return { text: "Demo — Synthetic Data", cls: "delayed", title: `${label} (offline synthetic quotes)` };
    }

    if (provider.delayed === true) {
      return { text: `${label} — Delayed`, cls: "delayed", title: `${label} (delayed market data)` };
    }

    if (provider.freshness === "live" || provider.delayed === false) {
      return { text: `${label} — Live`, cls: "live", title: `${label} (live market data)` };
    }

    return { text: label, cls: "delayed", title: label };
  }

  /**
   * Determine quote freshness state from backend quote fields.
   * Returns { status: 'loading' | 'fresh' | 'stale' | 'unavailable', label, timestamp }.
   */
  function getQuoteFreshness(quote, loading = false) {
    if (loading) {
      return { status: "loading", label: "Loading quote…", timestamp: "" };
    }
    if (!quote || typeof quote !== "object") {
      return { status: "unavailable", label: "Quote unavailable", timestamp: "" };
    }
    const ltp = Number(quote.ltp);
    const hasPrice = Number.isFinite(ltp) && ltp > 0;
    const timestamp = quote.timestamp || quote.as_of || quote.updated_at || "";

    if (!hasPrice || quote.freshness === "unavailable" || quote.available === false) {
      return { status: "unavailable", label: "Quote unavailable", timestamp };
    }
    if (quote.stale === true || quote.freshness === "stale") {
      return { status: "stale", label: "Stale quote", timestamp };
    }
    if (quote.delayed === true || quote.freshness === "delayed") {
      return { status: "stale", label: "Delayed quote", timestamp };
    }
    return { status: "fresh", label: "Fresh quote", timestamp };
  }

  return {
    MAX_ORDER_QTY,
    escapeHtml,
    fmtINR,
    clsSign,
    pnlSignPrefix,
    validateOrderQty,
    getProviderDisplay,
    getQuoteFreshness,
  };
});
