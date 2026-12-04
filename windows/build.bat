@echo off
REM Builds dist\LockIN.exe (single file, no console window). Needs Python 3.10+ from python.org.
cd /d "%~dp0"
py -m pip install --upgrade pyinstaller || goto :err
py -m PyInstaller --noconfirm --onefile --windowed --name LockIN ^
  --icon lockin.ico --paths ..\shared ^
  --add-data "lockin.ico;." --add-data "lockin.png;." ^
  lockin_desktop.pyw || goto :err
echo.
echo Done: %~dp0dist\LockIN.exe
echo Tip: open LockIN, Settings, tick "Start with Windows" so reminders never get missed.
goto :eof
:err
echo Build failed.
exit /b 1
