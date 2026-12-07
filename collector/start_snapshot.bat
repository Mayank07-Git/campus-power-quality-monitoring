@echo off
rem Snapshot part on its own (only with "snapshots = separate" in collector.ini).
rem Makes campus_live.db, campus_live_1min.csv, campus_history.db.gz from the day files.
rem Starts again by itself if it stops. Close this window to stop.
cd /d "%~dp0"
title Campus snapshot - do not close
set "PYEXE=py"
if exist "python_path.txt" set /p PYEXE=<python_path.txt
:again
"%PYEXE%" campus_snapshot.py
if %errorlevel%==3 (
  echo campus_snapshot.py is already running. This window stops now.
  if /i not "%~1"=="auto" pause
  exit /b
)
echo Snapshot stopped at %date% %time%. Restart in 60 seconds. Close this window to stop for good.
timeout /t 60 /nobreak >nul
goto again
