@echo off
rem Load new day files, then write the health report and the EN 50160 tables.
rem No pause: works by double-click (window shows the result) and in Windows Task Scheduler.
rem For a scheduled run with a log:   update.bat >> update.log 2>&1
rem
rem SRC = the folder with common_YYYY-MM-DD.db.
rem   Recommended: the folder the sciebo desktop client syncs.
rem   Optional: if sciebo_sync.ini exists next to this file, the day files are first downloaded
rem   from sciebo over WebDAV into SRC (your own app password, see README section 1b).
set SRC=%USERPROFILE%\Sciebo\Power Quality -group 3-2026_27 winter\Lab Data for power quality
set DB=%~dp0its.duckdb

rem Use the project venv (has duckdb/pandas/numpy); fall back to py if it is missing.
set PY=py
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"

echo %date% %time%  update start
if exist "%~dp0sciebo_sync.ini" (
    %PY% "%~dp0ingest\sciebo_sync.py" --ini "%~dp0sciebo_sync.ini" --dest "%SRC%" || goto :error
)
%PY% "%~dp0ingest\ingest.py" --src "%SRC%" --db "%DB%" || goto :error
%PY% "%~dp0ingest\health_report.py" --db "%DB%" --out "%~dp0health" --days 7 || goto :error
%PY% "%~dp0en50160\run_en50160.py" --db "%DB%" --out "%~dp0en50160_out" || goto :error
echo %date% %time%  update done. Open the newest file in the health folder in your browser.
exit /b 0

:error
echo %date% %time%  update FAILED - see the message above and Troubleshooting in README.md.
exit /b 1
