@echo off
REM Run LockIN straight from source (no build needed).
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw lockin_desktop.pyw %* & goto :eof)
where pythonw >nul 2>nul && (start "" pythonw lockin_desktop.pyw %* & goto :eof)
echo Could not find Python. Install Python 3.10+ from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH" and keep the "py launcher" option checked).
pause
exit /b 1
