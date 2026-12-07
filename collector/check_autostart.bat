@echo off
rem Shows which autostart is set up and whether the collector is running now. Changes nothing.
cd /d "%~dp0"
set "PYEXE=py"
if exist "python_path.txt" set /p PYEXE=<python_path.txt
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
echo --- Level 1 (at login, Startup folder)
if exist "%STARTUP%\ITS_common_collector.cmd" (echo   set up) else (echo   not set up)
echo --- Level 2 (at Windows start, Task Scheduler)
schtasks /query /tn "ITS common collector" /fo list 2>nul | findstr /i "Status Next Last" || echo   not set up
echo ---
"%PYEXE%" check_running.py
pause
