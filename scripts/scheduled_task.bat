@echo off
rem Without argument: create (or replace) the "Life ERP check items" scheduled task, which runs this file with the "run" argument every hour.
rem With the "run" argument: run check_venum.py and check_vinted.py.
setlocal
cd /d "%~dp0"

if /i "%~1"=="run" goto run

rem /np (run whether the user is logged on or not, without storing the password, so no console window pops up every hour) requires admin rights to create the task
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
schtasks /create /tn "Life ERP check items" /tr "\"%~f0\" run" /sc hourly /mo 1 /ru "%USERDOMAIN%\%USERNAME%" /np /f
set EXIT_CODE=%errorlevel%
pause
exit /b %EXIT_CODE%

:run
set EXIT_CODE=0
rem Run both even if the first fails; the crash is posted to Discord by the script itself
python check_venum.py || set EXIT_CODE=1
python check_vinted.py || set EXIT_CODE=1
exit /b %EXIT_CODE%
