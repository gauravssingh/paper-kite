# Beginner Starter Guide — paper-kite

A practical, step-by-step guide to go from a brand-new Zerodha account to confident, disciplined investing — starting with **₹0 at risk** using real NSE/BSE data.

> **Disclaimer:** This guide is educational and for practice with virtual money. It is not personalized financial advice.

---

## Phase 1: Safety First (Before Real Money)

1. **Keep segments simple:** On Zerodha Console, stick to **NSE/BSE Equity** only. Leave F&O (`NFO`/`BFO`), Currency, and Commodity **off** while learning.
2. **Use `CNC` (Cash & Carry / Delivery) only:** No intraday leverage (`MIS`), no bracket/cover orders (`BO`/`CO`).
3. **Complete Console hygiene:**
   - Nominee added & verified
   - External TOTP (2FA) enabled
   - No unwanted UPI Autopay / bank mandates
4. **Separate learning capital from emergency cash:** Only ever invest money you don't need for at least 3–5 years.

---

## Phase 2: Practice in Kite Paper (First 2–4 Weeks)

### Launch the dashboard
```bash
cd ~/projects/paper-kite
./server.py
# Open http://127.0.0.1:8795
```
Click **`? Guide`** in the top bar anytime for a quick glossary and data-source status.

### Suggested 1st-week exercises (with your ₹1,00,000 virtual cash)
1. **Compare ETFs vs individual stocks:**
   - Look at `NSE:NIFTYBEES` (tracks Nifty 50), `NSE:JUNIORBEES` (Nifty Next 50), `NSE:GOLDBEES` (gold).
   - Compare with large-cap stocks like `NSE:HDFCBANK`, `NSE:ICICIBANK`, `NSE:INFY`, `NSE:TCS`, `NSE:RELIANCE`.
2. **Notice transaction charges before buying:**
   - In the order ticket, compare **Est. Charges** for `NIFTYBEES` vs an individual stock at the same ₹ value — you'll see why ETFs have much lower STT than stocks.
3. **Buy in small tranches with journal notes:**
   - Always write a short **Journal Note** (*"Testing core Nifty 50 allocation"*, *"Checking dip entry"*). Future you will learn the most from reading why you bought.
4. **Practice both Market & Custom Test Price:**
   - Use **Market (Live Kite LTP)** during market hours (Mon–Fri, 9:15 AM – 3:30 PM IST).
   - Use **Custom Test Price** to simulate placing a Limit order at a lower/higher price.
5. **Check P&L without over-trading:**
   - Practice checking your **Holdings** once a day instead of every 5 minutes. Track **Realized P&L**, **Unrealized P&L**, and **Total Charges Paid**.

### Equivalent CLI commands (shared ledger)
```bash
./paper.py quote NIFTYBEES INFY
./paper.py buy NIFTYBEES 10 --note "core index ETF"
./paper.py portfolio
./paper.py sell NIFTYBEES 5 --note "testing partial exit"
./paper.py history
./paper.py reset --cash 100000 --yes   # fresh start anytime
```
Both the web UI and `./paper.py` read/write the same `paper_ledger.json`.

---

## Phase 3: Moving to Your First Real Trade

When you feel comfortable after a few weeks of paper tracking:

1. **Add a small amount of real funds** in the Kite app/web (`Funds → Add funds`).
2. **Verify your `kite` CLI session:**
   ```bash
   kite doctor
   ```
   *(If expired, run `kite auth login` in your terminal — sessions expire daily.)*
3. **Always preview charges & dry-run first:**
   - `kite` CLI dry-runs all order/GTT/alert commands by default unless `--confirm` is passed.
   - Start small (e.g., 1–2 units of a broad index ETF or blue-chip stock) using `CNC`.
4. **Use Zerodha Console for compliance/tax tracking** (P&L reports, contract notes, holding statements).

---

## Quick Reference

| Need | Command / Link |
| --- | --- |
| Open Paper Trading UI | `./server.py` → `http://127.0.0.1:8795` |
| CLI Paper Portfolio | `./paper.py portfolio` |
| Check real Kite account health | `kite doctor` |
| Refresh daily Kite login | `kite auth login` |
| Real Kite holdings (read-only) | `kite portfolio holdings` |
| Console nominee / segments | `https://console.zerodha.com` |
