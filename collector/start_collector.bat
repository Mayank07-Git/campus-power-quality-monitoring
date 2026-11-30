@echo off
rem Common collector: starts again by itself if it stops (network error, crash). Close this window to stop.
rem Do NOT sign out of Windows and do NOT shut down: that stops the recording. Lock the PC with Windows key + L.
cd /d "%~dp0"
title Common collector - do not close
:again
py collector.py
if %errorlevel%==3 (
  echo Another copy is already running. This window stops now.
  pause
  exit /b
)
echo Collector stopped at %date% %time%. Restart in 60 seconds. Close this window to stop for good.
timeout /t 60 /nobreak >nul
goto again
