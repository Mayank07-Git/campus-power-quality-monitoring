@echo off
rem LEVEL 2 autostart: the collector starts 2 minutes after Windows starts, even if NOBODY logs in.
rem *** Only with written approval from IT (Mr. Blumberg). Needs administrator rights. ***
rem It creates a Task Scheduler task that runs under this Windows account. Windows asks for the
rem account password once and stores it in Task Scheduler (not in our files).
rem The task runs in the background: there is NO window. Check it with check_autostart.bat.
rem Undo with remove_autostart.bat.
cd /d "%~dp0"
for /f "delims=" %%i in ('py -c "import sys; print(sys.executable)"') do set "PYFULL=%%i"
if not defined PYFULL (
  echo STOP: "py" did not answer. Is Python installed for this user?
  pause
  exit /b 1
)
> python_path.txt echo %PYFULL%
schtasks /create /tn "ITS common collector" /tr "\"%~dp0start_collector.bat\" auto" /sc onstart /delay 0002:00 /ru "%USERDOMAIN%\%USERNAME%" /rp * /rl LIMITED /f
if errorlevel 1 (
  echo.
  echo The task was NOT created. Usually: no administrator rights. Ask IT to run this file.
  pause
  exit /b 1
)
echo.
echo Done. Test it: restart the PC, do not log in, wait 5 minutes, then check sciebo / check_autostart.bat.
pause
