@echo off
setlocal
cd /d "%~dp0"
curl.exe -fsS --noproxy "*" --max-time 2 http://127.0.0.1:8011/api/system 2>NUL | findstr /C:"audit-v7-consolidated-r1" >NUL
if not errorlevel 1 (
    start "" http://127.0.0.1:8011
    exit /b
)
if not defined DEMO_R3_PYTHON set "DEMO_R3_PYTHON=python"
echo R3 offline demo   http://127.0.0.1:8011
echo Press Ctrl+C to stop.
"%DEMO_R3_PYTHON%" -B demo_r3.py
if errorlevel 1 pause
