@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "supervisor.py"
) else (
    python "supervisor.py"
)

exit /b %ERRORLEVEL%
