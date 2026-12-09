@echo off
title Uninstall Kyara Windows Auto-Start
cd /d "%~dp0"
echo ============================================================
echo Removing Kyara Auto-Start Task...
echo ============================================================
python kyara_launcher.py --uninstall
echo.
pause
