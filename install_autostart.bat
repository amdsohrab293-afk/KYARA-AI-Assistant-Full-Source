@echo off
title Install Kyara Windows Auto-Start
cd /d "%~dp0"
echo ============================================================
echo Installing Kyara Auto-Start at Windows Logon...
echo ============================================================
python kyara_launcher.py --install
echo.
pause
