#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

CHECK_ONLY=0
RUN_SETUP=0
for arg in "$@"; do
  case "$arg" in
    --check|--doctor) CHECK_ONLY=1 ;;
    --setup|--wizard) RUN_SETUP=1 ;;
    --demo) export PAPER_DATA_PROVIDER=demo ;;
    -h|--help)
      echo "Usage: ./start.sh [--setup] [--check] [--demo]"
      echo "  --setup  Run the interactive first-time setup wizard"
      echo "  --check  Run self-diagnostics without starting the server"
      echo "  --demo   Start with offline synthetic prices (no internet needed)"
      exit 0
      ;;
  esac
done

# Pick the newest installed Python >= 3.10 (avoids macOS system Python 3.9 LibreSSL warnings).
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  if command -v python3 >/dev/null 2>&1; then
    FOUND_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
    echo "[WARN] Only Python $FOUND_VER was found. Python 3.10+ is strongly recommended."
    echo "       Install a newer version: macOS 'brew install python' | Linux 'sudo apt install python3 python3-venv'"
    PYTHON_BIN="$(command -v python3)"
  else
    echo "[FAIL] python3 is not installed."
    echo "       Install Python 3.10+ from https://www.python.org/downloads/ and re-run ./start.sh."
    exit 1
  fi
fi

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment (.venv) with $("$PYTHON_BIN" -V)..."
  if ! "$PYTHON_BIN" -m venv .venv; then
    echo "[FAIL] Could not create .venv. On Ubuntu/Debian, install: sudo apt install python3-venv"
    exit 1
  fi
fi

if ! .venv/bin/python -c "import requests" >/dev/null 2>&1; then
  echo "Installing core dependencies (requests)..."
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

if [ "$RUN_SETUP" -eq 1 ]; then
  .venv/bin/python setup_wizard.py
elif [ ! -f ".env" ]; then
  if [ -t 0 ]; then
    .venv/bin/python setup_wizard.py
  elif [ -f ".env.example" ]; then
    cp .env.example .env
    echo "Created .env from .env.example (run ./start.sh --setup anytime to customize)."
  fi
fi

mkdir -p data

echo ""
if ! .venv/bin/python doctor.py; then
  exit 1
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  exit 0
fi

echo ""
exec .venv/bin/python server.py
