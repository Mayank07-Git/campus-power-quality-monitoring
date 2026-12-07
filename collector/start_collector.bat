@echo off
rem Common collector: starts again by itself if it stops (network error, crash). Close this window to stop.
rem Do NOT sign out of Windows and do NOT shut down: that stops the recording. Lock the PC with Windows key + L.
rem "start_collector.bat auto" = started automatically (Startup folder or Task Scheduler): no pause on exit.
cd /d "%~dp0"
title Campus collector - do not close
set "PYEXE=py"
if exist "python_path.txt" set /p PYEXE=<python_path.txt
:again
"%PYEXE%" campus_collector.py
if %errorlevel%==3 (
  echo Another copy is already running. This window stops now.
  if /i not "%~1"=="auto" pause
  exit /b
)
echo Collector stopped at %date% %time%. Restart in 60 seconds. Close this window to stop for good.
timeout /t 60 /nobreak >nul
goto again
