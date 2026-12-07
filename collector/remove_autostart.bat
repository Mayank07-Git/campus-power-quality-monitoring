@echo off
rem Removes the level 1 autostart (Startup folder) and, if it exists, the level 2 task.
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
if exist "%STARTUP%\ITS_common_collector.cmd" (
  del "%STARTUP%\ITS_common_collector.cmd"
  echo Removed the Startup file.
) else (
  echo No Startup file found.
)
schtasks /query /tn "ITS common collector" >nul 2>&1
if %errorlevel%==0 (
  schtasks /delete /tn "ITS common collector" /f
) else (
  echo No scheduled task found.
)
pause
