@echo off
cd /d "%~dp0"
if not exist .venv (echo Run setup.bat first. & pause & exit /b)
start "" /b cmd /c "timeout /t 6 >nul & start http://127.0.0.1:8001"
".venv\Scripts\python.exe" -m uvicorn app:app --port 8001
pause
