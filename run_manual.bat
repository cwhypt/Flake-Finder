@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Project Python environment not found. See docs\manual-microscope-quickstart.md
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m flakeid.manual gui
if errorlevel 1 pause
