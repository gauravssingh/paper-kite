@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo error: python is required (3.10+). Install from https://www.python.org/downloads/
  exit /b 1
)

if not exist ".venv" (
  echo Creating virtual environment ^(.venv^)...
  python -m venv .venv
)

.venv\Scripts\python -c "import requests" >nul 2>nul
if errorlevel 1 (
  echo Installing core dependencies...
  .venv\Scripts\pip install --quiet --upgrade pip
  .venv\Scripts\pip install --quiet -r requirements.txt
)

if not exist ".env" if exist ".env.example" (
  copy /y ".env.example" ".env" >nul
  echo Created .env from .env.example
)

if not exist "data" mkdir data

echo.
echo Starting paper-kite...
.venv\Scripts\python server.py
