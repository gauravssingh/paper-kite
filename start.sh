#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 is required (3.10+). Install Python from https://www.python.org/downloads/"
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment (.venv)..."
  python3 -m venv .venv
fi

if ! .venv/bin/python -c "import requests" >/dev/null 2>&1; then
  echo "Installing core dependencies..."
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "Created .env from .env.example (edit anytime to customize data source or password)."
fi

mkdir -p data

echo ""
echo "Starting paper-kite..."
exec .venv/bin/python server.py
