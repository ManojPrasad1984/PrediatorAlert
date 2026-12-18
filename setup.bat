@echo off
REM One-time setup for PredatorAlert on Windows
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
if not exist config.yaml copy config.example.yaml config.yaml
echo.
echo Setup done. Edit config.yaml, then run run.bat
pause
