# Cybertob installer for Windows.
#
# Automates everything that can be automated. Anything that needs a
# Cloudflare account, a domain or an Administrator password is printed as
# a manual step at the end, with the exact command to run.
#
# Run from an Administrator PowerShell if you want the scheduled tasks
# registered. Otherwise run from a normal PowerShell; the backend will
# still start, you just will not get the auto-restart watchdog.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1

$ErrorActionPreference = "Stop"

function Write-Step($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
function Write-Ok($text) { Write-Host "    OK  $text" -ForegroundColor Green }
function Write-Warn($text) { Write-Host "    WARN $text" -ForegroundColor Yellow }
function Write-Fail($text) { Write-Host "    FAIL $text" -ForegroundColor Red }

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot
Write-Host "Cybertob installer" -ForegroundColor White
Write-Host "Project root: $ProjectRoot"

# ── 1. Python ────────────────────────────────────────────────────────────
Write-Step "Checking Python"
$python = Get-Command py -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command python -ErrorAction SilentlyContinue }
if (-not $python) {
    Write-Fail "Python not found."
    Write-Host "    Install Python 3.11+ from https://www.python.org/downloads/"
    Write-Host "    (tick 'Add python.exe to PATH' during install) then re-run."
    exit 1
}
$pyExe = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
$pyVersion = & $pyExe --version 2>&1
Write-Ok "$pyVersion"

# ── 2. Ollama ───────────────────────────────────────────────────────────
Write-Step "Checking Ollama"
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
    Write-Warn "Ollama not found."
    Write-Host "    Download it from https://ollama.com/download/windows and install."
    Write-Host "    Then re-run this script."
    exit 1
}
Write-Ok "Ollama found"

$Model = "qwen2.5:7b"
Write-Step "Pulling model $Model (this can take a while the first time)"
& ollama pull $Model
if ($LASTEXITCODE -ne 0) {
    Write-Fail "ollama pull failed. Check your internet connection."
    exit 1
}
Write-Ok "Model ready"

# ── 3. Python dependencies ──────────────────────────────────────────────
Write-Step "Installing Python dependencies (hash-locked)"
& $pyExe -m pip install --require-hashes -r backend/requirements.lock
if ($LASTEXITCODE -ne 0) {
    Write-Fail "pip install failed."
    exit 1
}
Write-Ok "Dependencies installed"

# ── 4. .env ─────────────────────────────────────────────────────────────
Write-Step "Preparing .env"
if (Test-Path ".env") {
    Write-Ok ".env already exists, leaving it alone"
} else {
    Copy-Item ".env.example" ".env"
    # Generate a real secret key
    $secret = & $pyExe -c "import secrets; print(secrets.token_hex(32))"
    (Get-Content ".env") -replace "^SECRET_KEY=.*", "SECRET_KEY=$secret" | Set-Content ".env"
    # Generate a backup encryption key
    $backupKey = & $pyExe -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
    (Get-Content ".env") -replace "^BACKUP_ENCRYPTION_KEY=.*", "BACKUP_ENCRYPTION_KEY=$backupKey" | Set-Content ".env"
    # Generate a SearXNG secret
    $searxSecret = & $pyExe -c "import secrets; print(secrets.token_urlsafe(48))"
    (Get-Content ".env") -replace "^SEARXNG_SECRET=.*", "SEARXNG_SECRET=$searxSecret" | Set-Content ".env"
    Write-Ok ".env created with fresh keys"
    Write-Warn "Review .env and set CORS_ORIGINS to your real domain before going public."
}

# ── 5. SearXNG (optional) ──────────────────────────────────────────────
Write-Step "SearXNG (optional web search)"
$docker = Get-Command docker -ErrorAction SilentlyContinue
if (-not $docker) {
    Write-Warn "Docker not found. Web search will be unavailable."
    Write-Host "    Install Docker Desktop from https://www.docker.com/products/docker-desktop/"
    Write-Host "    then run: docker compose up -d"
} else {
    $answer = Read-Host "    Start SearXNG container now? (y/N)"
    if ($answer -eq "y" -or $answer -eq "Y") {
        & docker compose up -d
        if ($LASTEXITCODE -eq 0) { Write-Ok "SearXNG started" } else { Write-Warn "docker compose failed" }
    } else {
        Write-Warn "Skipped. Run 'docker compose up -d' later to enable web search."
    }
}

# ── 6. Scheduled tasks (optional, needs admin) ──────────────────────────
Write-Step "Scheduled tasks (optional auto-restart + backups)"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Warn "Not running as Administrator. Skipping scheduled tasks."
    Write-Host "    Re-run this script from an Administrator PowerShell to register them."
} else {
    $answer = Read-Host "    Register scheduled tasks (watchdog, backup, cleanup)? (y/N)"
    if ($answer -eq "y" -or $answer -eq "Y") {
        & powershell -ExecutionPolicy Bypass -File (Join-Path $ProjectRoot "scripts\fix_daily_tasks.ps1")
        Write-Ok "Scheduled tasks registered"
    } else {
        Write-Warn "Skipped."
    }
}

# ── 7. Start backend ────────────────────────────────────────────────────
Write-Step "Starting backend"
$existing = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Ok "Port 8000 already in use, assuming backend is running"
} else {
    Start-Process -FilePath $pyExe -ArgumentList "-m","uvicorn","backend.main:app","--host","127.0.0.1","--port","8000","--no-server-header","--no-access-log" -WorkingDirectory $ProjectRoot -WindowStyle Hidden
    Start-Sleep -Seconds 6
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 10
        Write-Ok "Backend is up: $($health.status)"
    } catch {
        Write-Fail "Backend did not start. Check backend/data/watchdog_err.log"
    }
}

# ── 8. Done ─────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "============================================" -ForegroundColor White
Write-Host "  Cybertob is installed." -ForegroundColor Green
Write-Host "============================================" -ForegroundColor White
Write-Host ""
Write-Host "Next steps (manual, need a Cloudflare account):"
Write-Host "  1. Create a free Cloudflare account and add your domain."
Write-Host "  2. Create a Cloudflare Tunnel (Zero Trust -> Networks -> Tunnels)."
Write-Host "  3. Point both cybertob.com and api.cybertob.com to http://127.0.0.1:8000"
Write-Host "  4. Install cloudflared as a Windows service with the tunnel token."
Write-Host "  5. Set CORS_ORIGINS in .env to https://cybertob.com,https://api.cybertob.com"
Write-Host "  6. Restart the backend."
Write-Host ""
Write-Host "Local address: http://127.0.0.1:8000"
Write-Host "Health check:  http://127.0.0.1:8000/health"
Write-Host ""
Write-Host "Read ABOUT.md or visit /about to understand what Cybertob is and is not."
