#!/usr/bin/env python3
"""Startup self-diagnosis & pre-flight checks for paper-kite.

Run standalone anytime:
    python doctor.py
    ./start.sh --check
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import ssl
import sys
from pathlib import Path
from typing import Any

import config

STATUS_OK = "OK"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"


def _check(name: str, status: str, detail: str, fix: str = "") -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def check_python() -> dict[str, str]:
    vi = sys.version_info
    ver = f"{vi.major}.{vi.minor}.{vi.micro}"
    ssl_ver = ssl.OPENSSL_VERSION
    if vi < (3, 10):
        return _check(
            "Python",
            STATUS_WARN,
            f"{ver} ({ssl_ver}) — older than recommended 3.10+",
            "Install Python 3.11+ (macOS: `brew install python`, Windows/Linux: python.org) and delete `.venv` before re-running `./start.sh`.",
        )
    if "LibreSSL" in ssl_ver and vi < (3, 11):
        return _check(
            "Python",
            STATUS_WARN,
            f"{ver} with {ssl_ver} (urllib3 SSL warning may appear)",
            "Prefer Python 3.11+ with OpenSSL (e.g. `brew install python`).",
        )
    return _check("Python", STATUS_OK, f"{ver} ({ssl_ver})")


def check_dependencies() -> dict[str, str]:
    if importlib.util.find_spec("requests") is None:
        return _check(
            "Dependencies",
            STATUS_FAIL,
            "Missing required package: `requests`",
            "Run `./start.sh` or `pip install -r requirements.txt`.",
        )
    return _check("Dependencies", STATUS_OK, "Core package `requests` installed")


def check_env_file() -> dict[str, str]:
    local_env = config.DEFAULT_LOCAL_ENV_FILE
    if local_env.is_file():
        return _check("Config (.env)", STATUS_OK, f"Loaded {local_env.name}")
    if config.LEGACY_OIDC_ENV_FILE.is_file():
        return _check("Config (.env)", STATUS_OK, f"Using legacy {config.LEGACY_OIDC_ENV_FILE}")
    return _check(
        "Config (.env)",
        STATUS_WARN,
        "No `.env` file found — using safe defaults",
        "Copy `.env.example` to `.env` to customize port, data provider, or password.",
    )


def check_data_dir() -> dict[str, str]:
    ledger_path = config.resolve_ledger_path()
    data_dir = ledger_path.parent
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".write_test.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return _check(
            "Data Storage",
            STATUS_FAIL,
            f"Cannot write to `{data_dir}` ({exc})",
            "Fix folder permissions or set `PAPER_DATA_DIR` to a writable directory in `.env`.",
        )

    if ledger_path.exists():
        try:
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "cash" not in data:
                raise ValueError("missing required fields")
            trades = len(data.get("trades", []) or [])
            return _check("Data Storage", STATUS_OK, f"{ledger_path} ({trades} trades, writable)")
        except Exception as exc:
            return _check(
                "Data Storage",
                STATUS_WARN,
                f"Existing ledger `{ledger_path}` looks corrupted ({exc})",
                "Back it up and move/delete it, or restore a valid JSON backup from the Account tab.",
            )
    return _check("Data Storage", STATUS_OK, f"{ledger_path} (will initialize ₹1,00,000 on first run)")


def check_port(host: str, port: int) -> dict[str, str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    bind_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        in_use = sock.connect_ex((bind_host, port)) == 0
    except OSError:
        in_use = False
    finally:
        sock.close()
    if in_use:
        return _check(
            "Port",
            STATUS_FAIL,
            f"{bind_host}:{port} is already in use",
            f"Stop the other process or start with another port: `PAPER_PORT={port + 1} ./start.sh` (or set `PAPER_PORT` in `.env`).",
        )
    return _check("Port", STATUS_OK, f"{host}:{port} is free")


def check_provider(*, network_probe: bool = True) -> dict[str, str]:
    configured = config.resolve_data_provider()
    kite_path = shutil.which("kite")

    if configured == "demo":
        return _check("Market Data", STATUS_OK, "Demo Mode (offline synthetic prices — ready)")

    if configured == "kite":
        if not kite_path:
            return _check(
                "Market Data",
                STATUS_FAIL,
                "`PAPER_DATA_PROVIDER=kite` but `kite` CLI was not found on PATH",
                "Install `kite` CLI and run `kite auth login`, or switch `.env` to `PAPER_DATA_PROVIDER=yahoo` (no API key needed) or `demo`.",
            )
        return _check("Market Data", STATUS_OK, f"Kite CLI found at {kite_path} (run `kite doctor` if quotes fail)")

    if configured == "auto" and kite_path:
        return _check("Market Data", STATUS_OK, f"Auto -> Kite CLI ({kite_path}); switch to `yahoo` if unauthenticated")

    # Yahoo (explicit or auto fallback)
    if not network_probe:
        return _check("Market Data", STATUS_OK, "Delayed · Yahoo Finance (no API key needed)")

    try:
        import urllib.request

        req = urllib.request.Request(
            "https://query1.finance.yahoo.com/v8/finance/chart/NIFTYBEES.NS?interval=1d&range=1d",
            headers={"User-Agent": "Mozilla/5.0 (compatible; paper-kite-doctor/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            if resp.status == 200:
                return _check("Market Data", STATUS_OK, "Delayed · Yahoo Finance (reachable, no API key needed)")
            return _check(
                "Market Data",
                STATUS_WARN,
                f"Yahoo Finance returned HTTP {resp.status}",
                "Quotes may be temporarily unavailable. For offline testing, set `PAPER_DATA_PROVIDER=demo` in `.env`.",
            )
    except Exception as exc:
        return _check(
            "Market Data",
            STATUS_WARN,
            f"Yahoo Finance not reachable right now ({type(exc).__name__})",
            "Check internet/firewall, or start offline with `PAPER_DATA_PROVIDER=demo ./start.sh`.",
        )


def check_auth(host: str) -> dict[str, str]:
    mode = config.resolve_auth_mode()
    if mode == "none":
        if host in ("0.0.0.0", "::"):
            return _check(
                "Auth",
                STATUS_WARN,
                "Open access (`PAPER_AUTH_MODE=none`) on all network interfaces (`0.0.0.0`)",
                "For LAN/VPS hosting, add `PAPER_AUTH_MODE=password` and `PAPER_PASSWORD=your-password` to `.env`.",
            )
        return _check("Auth", STATUS_OK, "Disabled (safe for local 127.0.0.1 use)")

    if mode == "password":
        pw = os.environ.get("PAPER_PASSWORD", "").strip()
        if not pw:
            return _check(
                "Auth",
                STATUS_FAIL,
                "`PAPER_AUTH_MODE=password` requires `PAPER_PASSWORD`",
                "Set `PAPER_PASSWORD=your-strong-password` in `.env` (or switch to `PAPER_AUTH_MODE=none` for local use).",
            )
        if len(pw) < 6:
            return _check(
                "Auth",
                STATUS_WARN,
                "Password login enabled, but `PAPER_PASSWORD` is short (< 6 chars)",
                "Use a stronger password if accessible outside localhost.",
            )
        return _check("Auth", STATUS_OK, "Password login enabled")

    # OIDC
    missing: list[str] = []
    if importlib.util.find_spec("jwt") is None:
        missing.append("PyJWT (`pip install -r requirements-optional.txt`)")
    for var in (
        "PAPER_KITE_OIDC_ISSUER",
        "PAPER_KITE_OIDC_CLIENT_ID",
        "PAPER_KITE_OIDC_CLIENT_SECRET",
        "PAPER_KITE_OIDC_STATE_SECRET",
    ):
        if not os.environ.get(var, "").strip():
            missing.append(var)
    if missing:
        return _check(
            "Auth",
            STATUS_FAIL,
            f"OIDC mode enabled but missing: {', '.join(missing)}",
            "Fill in the missing OIDC values in `.env`, or switch to `PAPER_AUTH_MODE=none` or `password`.",
        )
    return _check("Auth", STATUS_OK, "OIDC / Pocket ID SSO configured")


def check_storage() -> dict[str, str]:
    backend = os.environ.get("PAPER_STORAGE_BACKEND", "json").strip().lower()
    if importlib.util.find_spec("sqlite3") is None:
        return _check(
            "Storage",
            STATUS_WARN,
            "Python sqlite3 module unavailable; using JSON ledger",
            "Use a standard Python build with sqlite3 to enable PAPER_STORAGE_BACKEND=sqlite.",
        )
    if backend == "sqlite":
        import sqlite3

        db_path = config.resolve_ledger_path().with_suffix(".db")
        if db_path.exists():
            try:
                conn = sqlite3.connect(str(db_path), timeout=2.0)
                ok = conn.execute("PRAGMA quick_check").fetchone()
                conn.close()
                if not ok or ok[0] != "ok":
                    return _check("Storage", STATUS_FAIL, f"SQLite integrity check failed for {db_path}")
            except Exception as exc:
                return _check("Storage", STATUS_FAIL, f"Could not open SQLite DB: {exc}")
        return _check("Storage", STATUS_OK, f"SQLite backend enabled ({db_path.name})")
    return _check("Storage", STATUS_OK, "JSON ledger backend (opt in to SQLite with PAPER_STORAGE_BACKEND=sqlite)")


def run_diagnostics(*, check_port_free: bool = True, network_probe: bool = True) -> list[dict[str, str]]:
    config.load_all_env()
    host = os.environ.get("PAPER_HOST", "127.0.0.1")
    port = int(os.environ.get("PAPER_PORT", "8795"))
    results = [
        check_python(),
        check_dependencies(),
        check_env_file(),
        check_data_dir(),
        check_storage(),
        check_provider(network_probe=network_probe),
        check_auth(host),
    ]
    if check_port_free:
        results.append(check_port(host, port))
    return results


def print_report(results: list[dict[str, str]]) -> bool:
    """Print human-friendly diagnostics report. Returns True if no FAIL checks."""
    host = os.environ.get("PAPER_HOST", "127.0.0.1")
    port = int(os.environ.get("PAPER_PORT", "8795"))
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    icons = {STATUS_OK: "[OK]  ", STATUS_WARN: "[WARN]", STATUS_FAIL: "[FAIL]"}
    print("paper-kite pre-flight check")
    print("-" * 52)
    has_fail = False
    for r in results:
        print(f"  {icons[r['status']]} {r['name']:<14} {r['detail']}")
        if r["fix"]:
            print(f"         -> Fix: {r['fix']}")
        if r["status"] == STATUS_FAIL:
            has_fail = True
    print("-" * 52)
    if has_fail:
        print("Setup needs attention — fix the [FAIL] items above and re-run.")
    else:
        print(f"Ready! Open http://{display_host}:{port} in your browser.")
    return not has_fail


def main() -> None:
    network_probe = "--offline" not in sys.argv
    results = run_diagnostics(check_port_free=True, network_probe=network_probe)
    ok = print_report(results)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
