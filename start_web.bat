@echo off
REM Book Index Manager - Web Interface Launcher

echo ================================================
echo   Book Index Manager - Web Interface
echo ================================================
echo.
echo Starting web server...
echo.
echo Once started, open your browser to:
echo   http://127.0.0.1:5757
echo.
echo Press Ctrl+C to stop the server
echo ================================================
echo.

python web_app.py
pause
