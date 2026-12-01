@echo off
setlocal
REM ====================================================================
REM  install_tempo_tasks.cmd
REM  Registers TWO scheduled tasks that refresh the Tempo cache, WITHOUT
REM  using XML import (which kept hitting schtasks encoding errors). Each
REM  task is created with a plain schtasks command, then the "start as soon
REM  as possible after a missed start" (StartWhenAvailable) catch-up flag is
REM  applied with a short PowerShell call. No admin rights needed.
REM
REM    - "IndoBriefing Tempo Refresh PM"    daily 14:00
REM    - "IndoBriefing Tempo Refresh Night" daily 22:00
REM
REM  Run ONCE from the repo root:  tools\install_tempo_tasks.cmd
REM ====================================================================

set WRAPPER=%USERPROFILE%\Documents\Projects\indo-news-briefing\tools\refresh_tempo_cache.bat

if not exist "%WRAPPER%" (
    echo ERROR: cannot find %WRAPPER%
    echo Run this from the repo root, or fix the path at the top of this file.
    exit /b 1
)

set FAILED=

echo Registering afternoon task (2pm) ...
schtasks /Create /F /SC DAILY /ST 14:00 /TN "IndoBriefing Tempo Refresh PM" /TR "\"%WRAPPER%\""
if errorlevel 1 (echo   ^>^> PM task FAILED & set FAILED=1) else (echo   ^>^> PM task registered)

echo Registering night task (10pm) ...
schtasks /Create /F /SC DAILY /ST 22:00 /TN "IndoBriefing Tempo Refresh Night" /TR "\"%WRAPPER%\""
if errorlevel 1 (echo   ^>^> Night task FAILED & set FAILED=1) else (echo   ^>^> Night task registered)

echo.
echo Enabling catch-up (run at next wake if a scheduled start was missed) ...
powershell -NoProfile -Command "$s=New-ScheduledTaskSettingsSet -StartWhenAvailable; foreach($n in 'IndoBriefing Tempo Refresh PM','IndoBriefing Tempo Refresh Night'){ try { Set-ScheduledTask -TaskName $n -Settings $s | Out-Null; Write-Host ('   >> catch-up enabled for '+$n) } catch { Write-Host ('   >> could not set catch-up for '+$n) } }"

echo.
if defined FAILED (
    echo One or more tasks failed to register. See the messages above.
    exit /b 1
)
echo Both tasks registered.
echo.
echo Test one now (does not wait for its scheduled time):
echo     schtasks /Run /TN "IndoBriefing Tempo Refresh Night"
echo.
echo Each run appends output to:
echo     %USERPROFILE%\Documents\Projects\indo-news-briefing\tempo_refresh.log
echo.
echo To remove later:
echo     schtasks /Delete /F /TN "IndoBriefing Tempo Refresh PM"
echo     schtasks /Delete /F /TN "IndoBriefing Tempo Refresh Night"
endlocal
