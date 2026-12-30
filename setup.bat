@echo off
cd /d "%~dp0"
if not exist .venv uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
echo.
echo If there is no error above, now run start.bat
pause
