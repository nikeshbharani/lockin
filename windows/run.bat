@echo off
REM Run LockIN straight from source (no build needed).
cd /d "%~dp0"
start "" pyw lockin_desktop.pyw %*
