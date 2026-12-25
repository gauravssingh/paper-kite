# paper-kite

A lightweight, beginner-friendly **local paper-trading simulator and web dashboard** powered by **read-only** Zerodha `kite` CLI data.

Practice NSE/BSE `CNC` delivery investing with virtual cash, live quotes, historical candlestick charts, realistic Zerodha charge estimates (STT, stamp duty, exchange/SEBI fees, GST), and realized/unrealized P&L — with **₹0 at risk**.

New to investing? Start with [STARTER_GUIDE.md](STARTER_GUIDE.md).

> **Safety Guarantee:** `paper-kite` only ever invokes read-only `kite` subcommands (`market quote`, `market ltp`, `historical candles`, and `margins charges`). It **never** places real orders, GTTs, or alerts on your Zerodha account.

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

### Mobile (Light Mode)
| Overview | Watchlist | Chart | Trade |
| :---: | :---: | :---: | :---: |
| ![Mobile Overview Light](docs/screenshots/mobile-overview-light.png) | ![Mobile Watchlist Light](docs/screenshots/mobile-watchlist-light.png) | ![Mobile Chart Light](docs/screenshots/mobile-chart-light.png) | ![Mobile Trade Light](docs/screenshots/mobile-trade-light.png) |

---

## Features

- **Live Web Dashboard** (desktop & mobile responsive, dark/light theme):
  - **Watchlist** with live NSE/BSE quotes, day change %, add/remove symbols
  - **Interactive candlestick & volume chart** powered by [TradingView Lightweight Charts](https://tradingview.github.io/lightweight-charts/) (`5m`, `15m`, `1H`, `1D`)
  - **Order Ticket** for simulated Buy / Sell (`CNC`) with live Zerodha charge preview, Market or Custom Limit price, and journal notes
  - **Performance & P&L Hero Strip**, Holdings with weight & P&L pills, Trade History, Win Rate, and Account Reset
  - Built-in **`? Guide`** modal and **`Hints: On / Off`** toggle for beginners
- **CLI (`./paper.py`)** sharing the same local `paper_ledger.json` as the web UI
- **MCP Server (`mcp_server.py`)** exposing full read/write paper-trading tools, resources, and prompts to LLMs (Claude Desktop, Antigravity, Cursor, Claude Code) over `stdio` or `streamable-http`
- **Optional OIDC / Pocket ID SSO** (`oidc.py`): Authorization Code + PKCE (`S256`), HMAC-signed session cookies, JWKS signature verification, group & email allowlist gating, and `/api/me` profile dropdown (with `/healthz` kept public)

---

## Quick Start

### Prerequisites
- Python 3.11+
- Zerodha [`kite`](https://github.com/zerodha/kite-cli) CLI installed and authenticated (`kite doctor`)

### Install
```bash
git clone https://github.com/gauravssingh/paper-kite.git
cd paper-kite

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run the Web Dashboard
```bash
.venv/bin/python server.py
# Open http://127.0.0.1:8795
```

### CLI Usage
```bash
# Initialize with ₹1,00,000 virtual cash (default)
./paper.py init --cash 100000

# Check live quotes
./paper.py quote NIFTYBEES INFY TCS

# Simulate buys (uses live Kite LTP and Zerodha charge estimates)
./paper.py buy NIFTYBEES 10 --note "core index ETF test"
./paper.py buy INFY 2 --note "IT large-cap test"

# View portfolio & live P&L
./paper.py portfolio

# Simulate a sell
./paper.py sell INFY 1 --note "partial exit test"

# View trade journal
./paper.py history

# Reset account
./paper.py reset --cash 100000 --yes
```

All state is stored locally in `paper_ledger.json` (gitignored).

---

## Configuration

### Server & Ledger
| Variable | Default | Description |
| --- | --- | --- |
| `PAPER_HOST` | `127.0.0.1` | Bind address for `server.py` |
| `PAPER_PORT` | `8795` | HTTP port for `server.py` |
| `PAPER_LEDGER` | `./paper_ledger.json` | Path to local ledger JSON file |
| `PAPER_ALLOWED_HOSTS` | *(empty)* | Comma-separated allowed `Host` headers |

### Optional OIDC / Pocket ID SSO
Auth is **disabled by default** for local loopback use. To enable OIDC, place these in `~/.config/paper-kite/oidc.env` (`chmod 600`) or set `PAPER_KITE_OIDC_ENV_FILE`:

| Variable | Description |
| --- | --- |
| `PAPER_KITE_OIDC_ENABLED` | Set to `true` to require SSO |
| `PAPER_KITE_OIDC_ONLY` | Set to `true` to disallow unauthenticated access (`true` by default) |
| `PAPER_KITE_OIDC_ISSUER` | OIDC issuer URL (e.g. `https://id.example.com`) |
| `PAPER_KITE_OIDC_CLIENT_ID` | Confidential OIDC client ID |
| `PAPER_KITE_OIDC_CLIENT_SECRET` | Confidential OIDC client secret |
| `PAPER_KITE_OIDC_STATE_SECRET` | Random secret for HMAC-signing tx/session cookies |
| `PAPER_KITE_OIDC_SCOPES` | Default: `openid email profile groups` |
| `PAPER_KITE_OIDC_ALLOWED_GROUP` | Optional comma-separated group allowlist |
| `PAPER_KITE_OIDC_ALLOWED_EMAILS` | Optional comma-separated email allowlist |
| `PAPER_KITE_OIDC_SESSION_TTL_SECONDS` | Session lifetime (default: `2592000`) |

---

## MCP Server (Connect to LLMs)

`mcp_server.py` exposes the full `paper-kite` simulator via the Model Context Protocol (`stdio` by default, or `--transport streamable-http`). It shares `paper_ledger.json` with the web UI and CLI, and enforces the same **read-only Kite CLI** safety guarantee.

### Tools
| Tool | Description |
| --- | --- |
| `get_portfolio_state` | Full summary KPIs, holdings with weights/P&L, win rate, and watchlist quotes |
| `get_portfolio_snapshot_metrics` | Risk/diversification warnings (>25% concentration), HHI, fee drag, win/loss stats, and equity-curve drawdown/volatility/Sharpe |
| `get_quotes` | Live NSE/BSE quote snapshots (LTP, OHLC, prev close, change, circuits, volume) |
| `get_ltp` | Fast last-traded price lookup |
| `get_historical_candles` | Historical OHLCV candles (`5minute`, `15minute`, `60minute`, `day`) |
| `estimate_charges` | Exact Zerodha CNC charge breakdown before trading |
| `place_paper_order` | Simulate a CNC `BUY` or `SELL` order (supports `dry_run=True` preview mode) |
| `get_trade_history` | Filterable trade journal (newest first) |
| `get_watchlist` | Current watchlist with live quotes |
| `manage_watchlist` | Add or remove symbols (`add` / `remove`) |
| `reset_paper_account` | Reset virtual ledger (requires `confirm=True`) |

### Resources & Prompts
- **Resources:** `paper-kite://portfolio`, `paper-kite://trades`, `paper-kite://watchlist`
- **Prompts:** `portfolio_review`, `trade_checklist`

### Client Config (`stdio`)
Add this to your MCP client config (Claude Desktop, Antigravity, Cursor, etc.):
```json
{
  "mcpServers": {
    "paper-kite": {
      "command": "/Users/gauravsingh/projects/paper-kite/.venv/bin/python",
      "args": ["/Users/gauravsingh/projects/paper-kite/mcp_server.py"],
      "env": {
        "PATH": "/Users/gauravsingh/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
      }
    }
  }
}
```

### Optional Streamable HTTP Transport
```bash
.venv/bin/python mcp_server.py --transport streamable-http --host 127.0.0.1 --port 8796
```

---

## Tests

```bash
.venv/bin/python -m pytest -v
```

---

## Project Structure

```text
paper-kite/
├── paper.py           # CLI paper-trading engine & ledger management
├── server.py          # Local HTTP API & static web server
├── mcp_server.py      # MCP server (stdio / streamable-http) for LLMs
├── oidc.py            # Optional OIDC (Pocket ID) PKCE client & session helpers
├── web/
│   ├── index.html     # Dashboard layout (desktop + mobile)
│   ├── styles.css     # Dark/light theme & responsive styling
│   └── app.js         # Charts, watchlist, order ticket, profile & hints
├── tests/
│   └── test_oidc.py   # Unit & HTTP integration tests for OIDC
├── requirements.txt
├── STARTER_GUIDE.md   # Beginner's guide to safe equity investing
└── README.md
```

---

## Disclaimer

This project is for educational and simulation purposes using virtual money. It is not financial advice and is not affiliated with or endorsed by Zerodha.
