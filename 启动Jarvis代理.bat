@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Jarvis Protocol Bridge
echo   Base URL for WorkBuddy: http://127.0.0.1:8765/v1
echo ============================================
echo.
echo Keep this window open while using WorkBuddy.
echo Press Ctrl+C to stop.
echo.
python jarvis_proxy.py --port 8765
pause
