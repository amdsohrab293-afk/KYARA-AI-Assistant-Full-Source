@echo off
title Stop Kyara AI Assistant
cd /d "%~dp0"
echo Stopping Kyara servers and background services...
python kyara_launcher.py --stop
pause
