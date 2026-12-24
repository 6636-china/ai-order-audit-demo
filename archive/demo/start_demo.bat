@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
set "SYSTEM_TMP=%TEMP%\ai-order-audit-system-%RANDOM%.json"
curl.exe -fsS -o "%SYSTEM_TMP%" --max-time 2 http://127.0.0.1:8010/api/system >NUL 2>&1
if not errorlevel 1 (
    findstr /C:"audit-v7-consolidated-r1" "%SYSTEM_TMP%" >NUL
    if not errorlevel 1 goto running
    del "%SYSTEM_TMP%" >NUL 2>&1
    echo An older AI audit server is already running on port 8010.
    echo Stop that server first, then run this launcher again.
    pause
    exit /b 1
)
del "%SYSTEM_TMP%" >NUL 2>&1
echo Starting AI review demo on http://127.0.0.1:8010
echo Press Ctrl+C to stop the server.
python -m uvicorn app:app --host 127.0.0.1 --port 8010
exit /b
:running
del "%SYSTEM_TMP%" >NUL 2>&1
echo Audit v7 demo is already running on port 8010
start "" http://127.0.0.1:8010
