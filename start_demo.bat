@echo off
cd /d "%~dp0"
curl.exe -fsS -o NUL --max-time 2 http://127.0.0.1:8010/api/system >NUL 2>&1
if not errorlevel 1 goto running
echo Starting AI review demo on http://127.0.0.1:8010
echo Press Ctrl+C to stop the server.
python -m uvicorn app:app --host 127.0.0.1 --port 8010
exit /b
:running
echo Demo is already running on port 8010
start "" http://127.0.0.1:8010
