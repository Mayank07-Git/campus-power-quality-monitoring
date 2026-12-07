@echo off
rem LEVEL 1 autostart (no admin rights needed): the collector starts when THIS Windows user logs in.
rem It puts a small file into this user's Startup folder. It does not change Windows settings
rem and does not touch the meters. Undo with remove_autostart.bat.
rem Limit: after a restart, nothing runs until this user logs in again.
cd /d "%~dp0"
for /f "delims=" %%i in ('py -c "import sys; print(sys.executable)"') do set "PYFULL=%%i"
if not defined PYFULL (
  echo STOP: "py" did not answer. Is Python installed for this user?
  pause
  exit /b 1
)
> python_path.txt echo %PYFULL%
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
> "%STARTUP%\ITS_common_collector.cmd" (
  echo @echo off
  echo rem Starts the ITS common collector at login. Made by install_autostart.bat. Delete this file to stop it.
  echo timeout /t 60 /nobreak ^>nul
  echo start "Common collector - do not close" /min cmd /c ""%~dp0start_collector.bat" auto"
)
echo Done.
echo   Python:        %PYFULL%
echo   Startup file:  %STARTUP%\ITS_common_collector.cmd
echo The collector now starts 1 minute after this user logs in.
echo If it is already running, the second copy stops by itself (only one copy can run).
pause
