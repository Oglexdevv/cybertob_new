@echo off
REM ============================================================
REM  Cybertob backend RESTART (Windows)
REM  Stops the backend that is listening on 127.0.0.1:8000, then
REM  starts a fresh one in this window.
REM
REM  Use this when you changed code or .env settings and want the
REM  running server to pick them up, or when start_backend.bat says
REM  port 8000 is already in use.
REM
REM  Only a python.exe process is ever stopped. If something else
REM  holds the port, this script leaves it alone and says so.
REM ============================================================
cd /d "%~dp0"

echo Stopping the backend on port 8000 (if it is running) ...
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if (-not $c) { Write-Host 'Nothing was listening on port 8000.'; exit 0 }; $c.OwningProcess | Sort-Object -Unique | ForEach-Object { $p = Get-Process -Id $_ -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -eq 'python') { Stop-Process -Id $_ -Force; Write-Host ('Stopped Cybertob backend PID ' + $_) } else { Write-Host ('Port 8000 is held by ' + $p.ProcessName + ' (PID ' + $_ + '), which is not python - leaving it alone.') } }"

REM Give Windows a moment to release the socket. "ping" is used instead
REM of "timeout" because timeout fails when input is redirected.
ping -n 4 127.0.0.1 >nul

echo.
echo Starting a fresh backend on http://localhost:8000 ...
echo (Leave this window open. Close it to stop the backend.)
echo.
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-server-header --no-access-log
echo.
echo Backend stopped.
pause
