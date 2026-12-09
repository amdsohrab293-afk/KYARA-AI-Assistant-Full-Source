@echo off
title Kyara AI Assistant
cd /d "%~dp0"
echo ============================================================
echo Starting Kyara AI Assistant (Backend + Frontend)...
echo ============================================================
python kyara_launcher.py --once
if %ERRORLEVEL% EQU 0 (
    echo.
    echo Opening Kyara Web Interface in default browser...
    start http://127.0.0.1:7865
    echo.
    echo Kyara is running in the background.
    echo Run stop_kyara.bat to stop the servers.
) else (
    echo.
    echo [ERROR] Failed to start Kyara. Check logs in kyara-backend\logs\service\
)
pause
