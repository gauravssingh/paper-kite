"""Unified configuration and .env loader for self-hosted paper-kite.

Loads `./.env` by default (pure Python, no python-dotenv required) while keeping
`~/.config/paper-kite/oidc.env` as a backwards-compatible fallback for existing
OIDC setups.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT_DIR = Path(__file__).parent
DEFAULT_LOCAL_ENV_FILE = ROOT_DIR / ".env"
LEGACY_OIDC_ENV_FILE = Path.home() / ".config" / "paper-kite" / "oidc.env"

SYMBOL_RE = re.compile(r"^(NSE|BSE):[A-Z0-9&._-]{1,24}$")


def parse_env_file(path: Path, *, override: bool = False) -> bool:
    """Parse KEY=VALUE lines from an env file into os.environ."""
    if not path.is_file():
        return False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and (override or key not in os.environ):
            os.environ[key] = value
    return True


def load_all_env() -> None:
    """Load local `.env` first, then optional legacy OIDC env file ONLY when requested."""
    env_override = os.environ.get("PAPER_ENV_FILE")
    if env_override:
        parse_env_file(Path(env_override))
    else:
        parse_env_file(DEFAULT_LOCAL_ENV_FILE)

    oidc_env = os.environ.get("PAPER_KITE_OIDC_ENV_FILE")
    explicit_oidc = os.environ.get("PAPER_AUTH_MODE", "").strip().lower() == "oidc"
    legacy_flag = os.environ.get("PAPER_KITE_OIDC_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")
    if oidc_env:
        parse_env_file(Path(oidc_env))
    elif (explicit_oidc or legacy_flag) and LEGACY_OIDC_ENV_FILE.is_file():
        parse_env_file(LEGACY_OIDC_ENV_FILE)


def resolve_ledger_path() -> Path:
    """Determine where paper_ledger.json lives.

    Priority:
      1. Explicit PAPER_LEDGER env var
      2. Explicit PAPER_DATA_DIR env var -> <dir>/paper_ledger.json
      3. Existing legacy ./paper_ledger.json (for seamless upgrades)
      4. Default ./data/paper_ledger.json
    """
    explicit = os.environ.get("PAPER_LEDGER", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    data_dir = os.environ.get("PAPER_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir).expanduser() / "paper_ledger.json"
    legacy = ROOT_DIR / "paper_ledger.json"
    if legacy.exists():
        return legacy
    return ROOT_DIR / "data" / "paper_ledger.json"


def resolve_auth_mode() -> str:
    """Return normalized auth mode: 'none', 'password', or 'oidc'."""
    raw = os.environ.get("PAPER_AUTH_MODE", "").strip().lower()
    if raw in ("none", "password", "oidc"):
        return raw
    # Backwards compatibility with legacy OIDC flag
    oidc_flag = os.environ.get("PAPER_KITE_OIDC_ENABLED", "").strip().lower()
    if oidc_flag in ("1", "true", "yes", "on"):
        return "oidc"
    if os.environ.get("PAPER_PASSWORD", "").strip():
        return "password"
    return "none"


def resolve_data_provider() -> str:
    """Return normalized market data provider: 'auto', 'yahoo', 'demo', or 'kite'."""
    raw = os.environ.get("PAPER_DATA_PROVIDER", "auto").strip().lower()
    if raw in ("auto", "yahoo", "demo", "kite"):
        return raw
    return "auto"


def is_valid_symbol(symbol: str) -> bool:
    """Return True if normalized symbol matches strict NSE/BSE pattern."""
    return bool(SYMBOL_RE.match((symbol or "").strip().upper()))


def validate_symbol(symbol: str) -> str:
    """Normalize and strictly validate a symbol for safe subprocess/HTTP use."""
    s = (symbol or "").strip().upper()
    if not s:
        raise ValueError("Symbol cannot be empty.")
    if ":" not in s:
        s = f"NSE:{s}"
    if not is_valid_symbol(s):
        raise ValueError(f"Invalid symbol '{symbol}'. Expected format like INFY or NSE:NIFTYBEES.")
    return s
