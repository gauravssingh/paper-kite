# paper-kite

A lightweight, **self-hosted paper-trading simulator and web dashboard** for Indian equities & ETFs (NSE/BSE) — built so anyone can run their own copy in minutes with **plain Python** (no mandatory Docker, Pocket ID, or Zerodha API keys).

Practice `CNC` delivery investing with virtual cash, interactive candlestick charts, realistic Zerodha charge estimates (STT, stamp duty, exchange/SEBI fees, GST), and realized/unrealized P&L — with **₹0 at risk**.

New to investing? Start with [STARTER_GUIDE.md](STARTER_GUIDE.md).

> **Safety Guarantee:** `paper-kite` is strictly a simulation. Even when connected to the optional Zerodha `kite` CLI provider, it only invokes read-only subcommands (`market quote`, `market ltp`, `historical candles`, `margins charges`) and **never** places real orders, GTTs, or alerts.

---

## Screenshots

### Desktop (Dark Mode)
![paper-kite desktop dark mode](docs/screenshots/dashboard-dark.png)

### Desktop (Light Mode)
![paper-kite desktop light mode](docs/screenshots/dashboard-light.png)

### Mobile (Dark Mode)
| Overview | Watchlist | Chart | Trade |
| :---: | :---: | :---: | :---: |
| ![Mobile Overview Dark](docs/screenshots/mobile-overview.png) | ![Mobile Watchlist Dark](docs/screenshots/mobile-watchlist.png) | ![Mobile Chart Dark](docs/screenshots/mobile-chart.png) | ![Mobile Trade Dark](docs/screenshots/mobile-trade.png) |

---

## Quick Start (No Docker Needed)

### 1. One-command launcher (Recommended)
Requires **Python 3.10+**.

```bash
git clone https://github.com/gauravssingh/paper-kite.git
cd paper-kite
./start.sh        # macOS / Linux (use start.bat on Windows)
```

That script automatically creates `.venv`, installs the single core dependency (`requests`), copies `.env.example` → `.env`, and starts the dashboard at **http://127.0.0.1:8795**.

By default, `PAPER_DATA_PROVIDER=auto` uses:
- **Live Zerodha `kite` CLI** if installed & authenticated, otherwise
- **Free delayed Yahoo Finance** NSE/BSE quotes (no API key or login needed).

### 2. Manual Python setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python server.py
```

### 3. Optional: Docker
If you prefer containers, `Dockerfile` and `docker-compose.yml` are included:
```bash
docker compose up -d
# Open http://localhost:8795 (data persists in ./data)
```

---

## Configuration (`.env`)

All settings live in one `.env` file (copied from [`.env.example`](.env.example)):

| Variable | Default | Description |
| --- | --- | --- |
| `PAPER_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` for LAN/VPS hosting) |
| `PAPER_PORT` | `8795` | HTTP port |
| `PAPER_DATA_DIR` | `./data` | Directory holding `paper_ledger.json` |
| `PAPER_DATA_PROVIDER` | `auto` | `auto`, `yahoo` (delayed, free), `demo` (offline), or `kite` (live read-only CLI) |
| `PAPER_AUTH_MODE` | `none` | `none` (local), `password` (simple login), or `oidc` (optional SSO) |
| `PAPER_PASSWORD` | *(empty)* | Required when `PAPER_AUTH_MODE=password` |
| `PAPER_SESSION_SECRET` | *(random)* | Optional secret so password sessions survive restarts |
| `PAPER_ALLOWED_HOSTS` | *(empty)* | Optional comma-separated allowed `Host` headers |

### Protecting a LAN or VPS Instance
Set two lines in `.env` — no SSO server required:
```env
PAPER_HOST=0.0.0.0
PAPER_AUTH_MODE=password
PAPER_PASSWORD=your-strong-password
```

---

## Features

- **Live Web Dashboard** (desktop & mobile responsive, dark/light theme with WCAG AA light-theme contrast)
- **Mobile Holding & Trade History Cards** on narrow screens (`<=768px`) with non-color `▲`/`▼` P&L indicators and keyboard-accessible navigation
- **Offline-ready Vendored Frontend Assets** (`lightweight-charts@5.4.0`, `marked@12.0.2`, `dompurify@3.2.4` under `web/vendor/`) with isolated chart error/stale/retry states so the dashboard stays usable without a CDN
- **Provider-Aware Market Status** reflecting backend metadata (`Demo — Synthetic Data`, `Yahoo — Delayed`, `Kite — Live`, stale/unavailable quote states)
- **Strict Order Quantity Validation** rejecting fractional, zero, negative, non-numeric, and oversized quantities across all order and Coach confirmation workflows
- **Watchlist** with NSE/BSE quotes, day change %, accessible search combobox, and add/remove symbols
- **Interactive candlestick & volume chart** (`5m`, `15m`, `1H`, `1D`) via TradingView Lightweight Charts
- **Order Ticket** for simulated `BUY` / `SELL` (`CNC`) with live Zerodha charge estimates (pure-Python fallback or exact `kite` API), Market or Custom Limit price, and journal notes
- **Performance & P&L Hero Strip**, Holdings weights, Trade History, Win Rate, **JSON Backup & Restore**, and Account Reset
- **Built-in `? Guide` modal** and **`Hints: On / Off`** toggle for beginners
- **Shared CLI (`./paper.py`)** using the same local ledger as the web UI

---

## Optional Power-User Extras

Install optional dependencies only if you need them:
```bash
pip install -r requirements-optional.txt
```

- **Live Zerodha `kite` CLI:** Install `kite`, run `kite auth login`, and set `PAPER_DATA_PROVIDER=kite` (or leave `auto`).
- **OIDC / Pocket ID SSO:** Set `PAPER_AUTH_MODE=oidc` and configure `PAPER_KITE_OIDC_*` variables in `.env` (or `~/.config/paper-kite/oidc.env`).
- **MCP Server (LLMs):** Run `python mcp_server.py` (`stdio` or `--transport streamable-http`) to connect Claude Desktop, Cursor, or Antigravity to your virtual portfolio.
  ```json
  {
    "mcpServers": {
      "paper-kite": {
        "command": "/path/to/paper-kite/.venv/bin/python",
        "args": ["/path/to/paper-kite/mcp_server.py"]
      }
    }
  }
  ```

---

## Tests

```bash
# Backend unit, security, concurrency & HTTP tests
.venv/bin/python -m pytest -v

# Zero-dependency frontend unit & static regression tests
node --test tests/frontend_utils.test.js
```

---

## Project Structure

```text
paper-kite/
├── start.sh / start.bat       # One-command launchers (no Docker required)
├── .env.example               # Single self-hosting config template
├── config.py                  # Env loader, path resolution & symbol validation
├── providers.py               # Pluggable data providers (auto, yahoo, demo, kite)
├── auth.py                    # Simple single-password session auth
├── paper.py                   # CLI engine, Decimal accounting & ledger management
├── storage.py                 # Optional SQLite LedgerStore & safe JSON migration
├── server.py                  # HTTP API & static web server
├── coach.py                   # Rule-based & optional LLM Trading Coach
├── oidc.py                    # Optional OIDC / Pocket ID SSO client
├── mcp_server.py              # Optional MCP server for LLMs
├── Dockerfile / docker-compose.yml  # Optional container setup (localhost-only default)
├── web/                       # Frontend (index.html, styles.css, app.js, utils.js, vendor/)
├── tests/                     # Backend pytest & frontend Node unit/regression tests
└── STARTER_GUIDE.md           # Beginner's guide to safe equity investing
```

---

## Accounting Policy, SQLite & Security

- **Fee-inclusive weighted-average cost basis (`Decimal` math):** Buy-side charges are added to the holding's `cost_basis` (and reflected in `avg_price`), and sell-side charges are deducted from `net_proceeds`. Every trade preserves the invariant `cash + sum(cost_basis) == starting_cash + realized_pnl`. Backdated trades (`--date` / `trade_date`) replay chronologically with sequential IDs.
- **Optional SQLite backend:** JSON (`paper_ledger.json`) remains the default. To migrate safely (preserving the original JSON and creating a timestamped backup):
  ```bash
  python paper.py migrate-sqlite
  export PAPER_STORAGE_BACKEND=sqlite
  ```
- **Secure defaults:**
  - `docker-compose.yml` binds `${PAPER_BIND_IP:-127.0.0.1}:${PAPER_PORT:-8795}:8795` (localhost-only by default).
  - `mcp_server.py --transport streamable-http` **fails closed (`401`)** unless `PAPER_KITE_MCP_TOKEN` is set; `CF-Connecting-IP` is trusted only when `PAPER_KITE_MCP_TRUST_CF_PROXY=1`.
  - `POST /api/backup/restore` validates the full schema (rejecting `NaN`/`Infinity`, fractional quantities, negative charges, duplicate IDs) and creates a `paper_ledger.pre-restore-*.json` backup before restoring.

---

## Disclaimer

This project is for educational and simulation purposes using virtual money. It is not financial advice and is not affiliated with or endorsed by Zerodha.
