@echo off
REM Start PredatorAlert. Close this window or press Ctrl+C to stop.
call .venv\Scripts\activate.bat
python -m predatoralert --config config.yaml
pause
