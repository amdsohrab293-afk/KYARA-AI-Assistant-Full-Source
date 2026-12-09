@echo off
title Kyara AI Assistant
echo Starting Kyara Backend and Frontend servers...
cd /d "%~dp0kyara-backend"
python scripts\start_kyara.py
pause
