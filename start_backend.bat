@echo off
REM ============================================================
REM  Cybertob local backend starter (Windows)
REM  Double-click this to run the FastAPI server on port 8000.
REM  - The site then works at  http://localhost:8000
REM  - CAPTCHA on localhost uses Cloudflare TEST keys automatically
REM    (see .env: TURNSTILE_LOCAL_SITE_KEY / TURNSTILE_LOCAL_SECRET_KEY)
REM  - cybertob.com / api.cybertob.com work as long as this window
REM    stays open AND the "Cloudflared" Windows service is running.
REM
REM  NOTE: You normally do NOT need this file. The scheduled task
REM  "Cybertob Backend (watchdog)" starts the server automatically and
REM  restarts it within 5 minutes if it ever stops.
REM ============================================================
cd /d "%~dp0"

REM If Cybertob is already answering, do not start a second copy:
REM Windows refuses to bind 127.0.0.1:8000 twice and uvicorn then dies
REM with the confusing "[WinError 10013] An attempt was made to access a
REM socket in a way forbidden by its access permissions". That error is
REM never a permissions problem for the owner - it means "already running".
curl.exe -s -o NUL --max-time 3 http://127.0.0.1:8000/health
if not errorlevel 1 (
  echo.
  echo Cybertob is ALREADY running at http://localhost:8000
  echo Nothing to start - the site is up.
  echo.
  echo To restart it from scratch, double-click restart_backend.bat
  echo.
  pause
  exit /b 0
)

REM Something may hold port 8000 without answering (hung or half-started).
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }"
if errorlevel 1 (
  echo.
  echo Port 8000 is in use, but Cybertob is not answering on it.
  echo Double-click restart_backend.bat to stop the old copy and start fresh.
  echo.
  pause
  exit /b 1
)

echo Starting Cybertob backend on http://localhost:8000 ...
echo (Leave this window open. Close it to stop the backend.)
echo.
REM Bind to loopback ONLY. Cloudflare Tunnel connects to 127.0.0.1:8000,
REM so 0.0.0.0 would expose the API to every device on the local network
REM for no benefit. --no-server-header stops the origin from advertising
REM "server: uvicorn". --no-access-log keeps every visitor's IP address out
REM of the plaintext watchdog_out.log; security events still go to the
REM audit database and the redacted application log.
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-server-header --no-access-log
echo.
echo Backend stopped.
pause
