@echo off
REM Builds dist\LockIN.exe (single file, no console window). Needs Python 3.10+ from python.org.
cd /d "%~dp0"
set PY=py
where py >nul 2>nul || set PY=python
%PY% -m pip install --upgrade pyinstaller || goto :err
REM Which build this is (the commit, if built from git), for Settings and problem reports
%PY% ..\shared\lockin_report.py stamp build\stamp || goto :err
%PY% -m PyInstaller --noconfirm --onefile --windowed --name LockIN ^
  --icon lockin.ico --paths ..\shared --paths build\stamp --hidden-import lockin_build ^
  --add-data "lockin.ico;." --add-data "lockin.png;." ^
  lockin_desktop.pyw || goto :err
echo.
echo Done: %~dp0dist\LockIN.exe
echo Tip: open LockIN, Settings, turn on "Start with Windows" so reminders never get missed.
goto :eof
:err
echo Build failed.
exit /b 1
