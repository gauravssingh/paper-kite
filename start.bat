@echo off
setlocal
cd /d "%~dp0"

set CHECK_ONLY=0
set RUN_SETUP=0
for %%A in (%*) do (
  if "%%A"=="--check" set CHECK_ONLY=1
  if "%%A"=="--doctor" set CHECK_ONLY=1
  if "%%A"=="--setup" set RUN_SETUP=1
  if "%%A"=="--wizard" set RUN_SETUP=1
  if "%%A"=="--demo" set PAPER_DATA_PROVIDER=demo
)

where python >nul 2>nul
if errorlevel 1 (
  echo [FAIL] python is not installed.
  echo        Install Python 3.10+ from https://www.python.org/downloads/ ^(check "Add Python to PATH"^).
  exit /b 1
)

if not exist ".venv" (
  echo Creating virtual environment ^(.venv^)...
  python -m venv .venv
)

.venv\Scripts\python -c "import requests" >nul 2>nul
if errorlevel 1 (
  echo Installing core dependencies ^(requests^)...
  .venv\Scripts\pip install --quiet --upgrade pip
  .venv\Scripts\pip install --quiet -r requirements.txt
)

if "%RUN_SETUP%"=="1" (
  .venv\Scripts\python setup_wizard.py
) else if not exist ".env" (
  .venv\Scripts\python setup_wizard.py
)

if not exist "data" mkdir data

echo.
.venv\Scripts\python doctor.py
if errorlevel 1 exit /b 1

if "%CHECK_ONLY%"=="1" exit /b 0

echo.
.venv\Scripts\python server.py
