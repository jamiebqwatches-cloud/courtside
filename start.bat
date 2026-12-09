@echo off
rem Double-click to run Courtside on this PC. Phones on the same Wi-Fi can scan the QR codes.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Setting up for the first time...
  python -m venv .venv && .venv\Scripts\python -m pip install -q -r requirements.txt
)
start "" http://localhost:8000
.venv\Scripts\python run.py
