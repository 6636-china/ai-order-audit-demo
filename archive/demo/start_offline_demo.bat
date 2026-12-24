@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
curl.exe -fsS --noproxy "*" --max-time 2 http://127.0.0.1:8011/api/system 2>NUL | findstr /C:"audit-v7-consolidated-r1" >NUL
if not errorlevel 1 (
    start "" http://127.0.0.1:8011
    exit /b
)
if not defined DEMO_PYTHON set "DEMO_PYTHON=python"
echo Offline demo   http://127.0.0.1:8011
echo Press Ctrl+C to stop.
"%DEMO_PYTHON%" -B -m archive.demo.offline_demo
if errorlevel 1 pause
