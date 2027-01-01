#!/usr/bin/env python3
"""Read-only health check for the Cybertob laptop deployment.

Run this after any change and once a week:

    py scripts/doctor.py

It answers the questions the owner actually needs:

  * Is the backend answering, and is it bound to loopback only?
  * Are the public domains and the tunnel working?
  * Are the three scheduled tasks ready, and did they run successfully?
  * Is the newest encrypted backup recent?
  * Is the database healthy and is the audit chain intact?
  * Are Ollama and SearXNG reachable?
  * Is disk space safe, and are the critical settings present?

It never prints a secret value, never changes a file, and never sends
chat content anywhere. Public checks can be skipped with `--offline`.
Exit code 0 means no failures (warnings may remain), 1 means at least one
failure that needs attention.

The detailed recovery steps for every FAIL are kept in the operator's private runbook.
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

TASKS = (
    "Cybertob Backend (watchdog)",
    "Cybertob Database Backup",
    "Cybertob Token Cleanup",
)
# The audit chain has one documented historical break from the
# 2026-10-31 concurrent-refresh incident (ids 105 and 106). The owner
# deliberately did not rewrite history. Any other break is a real failure.
KNOWN_AUDIT_BREAKS = {105, 106}

MIN_FREE_DISK_FAIL = 1 * 1024 ** 3
MIN_FREE_DISK_WARN = 5 * 1024 ** 3
BACKUP_FAIL_HOURS = 48
BACKUP_WARN_HOURS = 36


class Report:
    """Small PASS/WARN/FAIL collector with a readable summary."""

    def __init__(self):
        self.ok_count = 0
        self.warning_count = 0
        self.failure_count = 0

    @staticmethod
    def _line(prefix, label, detail=""):
        suffix = f" - {detail}" if detail else ""
        print(f"{prefix} {label}{suffix}")

    def ok(self, label, detail=""):
        self.ok_count += 1
        self._line("[OK]  ", label, detail)

    def warn(self, label, detail=""):
        self.warning_count += 1
        self._line("[WARN]", label, detail)

    def fail(self, label, detail=""):
        self.failure_count += 1
        self._line("[FAIL]", label, detail)

    def info(self, label, detail=""):
        self._line("[INFO]", label, detail)

    def summary(self) -> int:
        print()
        print(
            f"Summary: {self.ok_count} OK, {self.warning_count} warning(s), "
            f"{self.failure_count} failure(s)"
        )
        if self.failure_count:
            print("Fix the failures above before inviting users.")
            return 1
        if self.warning_count:
            print("No outages found. The warnings are worth fixing when you can.")
            return 0
        print("Everything checked out.")
        return 0


def _http_get(url: str, timeout: float = 5.0):
    import httpx

    return httpx.get(url, timeout=timeout, follow_redirects=True)


def _powershell(script: str):
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            completed.stderr.strip() or f"PowerShell exited {completed.returncode}"
        )
    output = completed.stdout.strip().lstrip("\ufeff")
    return output


_TASK_SCRIPT = r"""
$names = @('Cybertob Backend (watchdog)','Cybertob Database Backup','Cybertob Token Cleanup')
$out = foreach ($n in $names) {
  $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
  if (-not $t) {
    [pscustomobject]@{ name = $n; found = $false }
  } else {
    $i = Get-ScheduledTaskInfo -TaskName $n -ErrorAction SilentlyContinue
    [pscustomobject]@{
      name = $n
      found = $true
      state = [string]$t.State
      last_result = [int64]$i.LastTaskResult
      last_run = $(if ($i.LastRunTime) { $i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss') } else { '' })
      next_run = $(if ($i.NextRunTime) { $i.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss') } else { '' })
      working_dir = (($t.Actions | ForEach-Object { $_.WorkingDirectory }) -join ';')
      disallow_battery = [bool]$t.Settings.DisallowStartIfOnBatteries
      stop_battery = [bool]$t.Settings.StopIfGoingOnBatteries
      start_when_available = [bool]$t.Settings.StartWhenAvailable
    }
  }
}
$out | ConvertTo-Json -Compress
"""


def _format_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _load_config():
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from backend.core import config

    return config


def _check_config(report: Report):
    try:
        config = _load_config()
    except Exception as exc:
        report.fail("Configuration", f"could not load .env: {exc}")
        return None

    if config.SECRET_KEY and config.BACKUP_ENCRYPTION_KEY:
        report.ok("Critical keys", "SECRET_KEY and BACKUP_ENCRYPTION_KEY are set")
    else:
        missing = []
        if not config.SECRET_KEY:
            missing.append("SECRET_KEY")
        if not config.BACKUP_ENCRYPTION_KEY:
            missing.append("BACKUP_ENCRYPTION_KEY")
        report.fail("Critical keys", "missing: " + ", ".join(missing))

    if config.DEBUG:
        report.fail("Debug mode", "DEBUG=true is not safe for the live site")
    else:
        report.ok("Debug mode", "off")

    security_ok = (
        config.REQUIRE_2FA
        and config.REQUIRE_INVITE_CODE
        and config.PRIVATE_BETA_NOINDEX
    )
    if security_ok:
        report.ok(
            "Beta security flags",
            "2FA on, invite codes on, private-beta noindex on",
        )
    else:
        report.warn(
            "Beta security flags",
            "one is off: "
            + ", ".join(
                label
                for label, enabled in (
                    ("2FA", config.REQUIRE_2FA),
                    ("invite codes", config.REQUIRE_INVITE_CODE),
                    ("private-beta noindex", config.PRIVATE_BETA_NOINDEX),
                )
                if not enabled
            ),
        )

    if config.TURNSTILE_ENABLED:
        if config.TURNSTILE_SITE_KEY and config.TURNSTILE_SECRET_KEY:
            report.ok("CAPTCHA", "Turnstile is enabled with production keys")
        else:
            report.fail("CAPTCHA", "Turnstile is enabled but a key is empty")
    else:
        report.warn("CAPTCHA", "Turnstile is disabled")

    report.info(
        "Feature flags",
        f"signup={'open' if config.SIGNUP_ENABLED else 'closed'}, "
        f"weather={'on' if config.WEATHER_ENABLED else 'off'}, "
        f"search={'configured' if config.SEARXNG_URL else 'off'}",
    )
    if config.SECURITY_CONTACT_EMAIL:
        report.ok("Security contact", "configured")
    else:
        report.info(
            "Security contact",
            "none configured (private beta; security.txt returns 404)",
        )
    return config


def _check_health(report: Report, offline: bool):
    local_url = "http://127.0.0.1:8000/health"
    backend_up = False
    try:
        response = _http_get(local_url, timeout=5.0)
        data = response.json()
        if response.status_code == 200 and data.get("status"):
            backend_up = True
            report.ok("Local backend", f"{data.get('status')} ({local_url})")
        else:
            report.fail(
                "Local backend",
                f"unexpected response {response.status_code} from {local_url}",
            )
    except Exception as exc:
        report.fail("Local backend", f"not answering: {exc}")

    if offline:
        report.info("Public domains", "skipped (--offline)")
        return backend_up

    public = {
        "cybertob.com health": "https://cybertob.com/health",
        "api.cybertob.com health": "https://api.cybertob.com/health",
        "cybertob.com privacy page": "https://cybertob.com/privacy",
        "cybertob.com terms page": "https://cybertob.com/terms",
        "cybertob.com stylesheet": "https://cybertob.com/static/style.css",
    }
    failures = 0
    for label, url in public.items():
        try:
            response = _http_get(url, timeout=10.0)
            if response.status_code == 200:
                report.ok(label, "200")
            else:
                failures += 1
                report.fail(label, f"HTTP {response.status_code}")
        except Exception as exc:
            failures += 1
            report.warn(label, f"could not reach it: {exc}")

    if failures:
        report.warn(
            "Public reachability",
            "some public checks failed; check internet, the Cloudflared service "
            "and the tunnel",
        )
    return backend_up


def _check_public_security_headers(report: Report, offline: bool, config=None):
    """Every Content-Security-Policy header is enforced by the browser.

    The app sends one nonce policy. If something in front of it (for example
    a Cloudflare Transform Rule or a client-side security rule) adds a second
    policy, the browser intersects them: the extra `default-src 'self'`
    blocks the Turnstile script and every fetch to api.cybertob.com, so the
    login page silently loses its captcha and cannot sign anyone in. This
    check turns that invisible breakage into a named failure.
    """
    if offline:
        report.info("Public CSP headers", "skipped (--offline)")
        return

    url = "https://cybertob.com/"
    try:
        response = _http_get(url, timeout=10.0)
    except Exception as exc:
        report.warn("Public CSP headers", f"could not reach {url}: {exc}")
        return

    policies = response.headers.get_list("content-security-policy")
    if not policies:
        report.warn(
            "Public CSP headers",
            "the served page has no Content-Security-Policy; expected the app's nonce policy",
        )
        return
    if len(policies) > 1:
        report.fail(
            "Public CSP headers",
            f"{len(policies)} Content-Security-Policy headers reach the browser; "
            "the extra one blocks Turnstile and api.cybertob.com. Remove it in the "
            "Cloudflare dashboard.",
        )
        return

    policy = policies[0]
    turnstile_enabled = bool(getattr(config, "TURNSTILE_ENABLED", False))
    if "nonce-" not in policy:
        report.fail(
            "Public CSP headers",
            "the served policy is not the app's nonce policy; it may block scripts",
        )
        return
    if turnstile_enabled and "challenges.cloudflare.com" not in policy:
        report.fail(
            "Public CSP headers",
            "Turnstile is enabled but challenges.cloudflare.com is missing from the served policy",
        )
        return
    report.ok("Public CSP headers", "single nonce policy, no duplicate header")


def _listening_on(port: int):
    # Normally the TCP-only form is enough. If Windows returns an empty
    # table (seen intermittently on this machine), retry without the
    # protocol filter before deciding nothing is listening.
    for arguments in (["netstat", "-ano", "-p", "tcp"], ["netstat", "-ano"]):
        completed = subprocess.run(
            arguments,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        listeners = []
        for line in completed.stdout.splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[0].upper() != "TCP":
                continue
            local_address, state, pid = parts[1], parts[3], parts[4]
            if state.upper() == "LISTENING" and local_address.endswith(f":{port}"):
                listeners.append((local_address, pid))
        if listeners:
            return listeners
    return []


_PROCESS_SCRIPT = r"""
$out = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
  Where-Object { $_.CommandLine -like '*uvicorn*backend.main:app*' } |
  ForEach-Object {
    [pscustomobject]@{ pid = $_.ProcessId; command_line = $_.CommandLine }
  }
$out | ConvertTo-Json -Compress
"""


def _uvicorn_processes():
    """Return uvicorn processes and their command lines.

    Windows occasionally reports the listening socket with PID 0 while
    the backend is clearly serving. The process command line is the
    reliable source for the actual `--host` binding in that case.
    """
    try:
        output = _powershell(_PROCESS_SCRIPT)
    except Exception:
        return []
    if not output:
        return []
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    return [item for item in data if item.get("command_line")]


def _argument(command_line: str, name: str):
    match = re.search(
        rf"--{name}[ =](?:\"([^\"]+)\"|'([^']+)'|(\S+))",
        command_line,
        re.IGNORECASE,
    )
    if not match:
        return None
    return next(group for group in match.groups() if group)


def _check_port(report: Report, backend_up: bool):
    try:
        listeners = _listening_on(8000)
    except Exception as exc:
        report.warn("Port 8000", f"could not inspect listeners: {exc}")
        listeners = []

    processes = _uvicorn_processes()
    unsafe_hosts = []
    loopback_hosts = []
    for process in processes:
        host = _argument(process["command_line"], "host")
        pid = process.get("pid")
        if host is None:
            # Uvicorn's default is loopback, but do not claim certainty.
            continue
        if host in ("127.0.0.1", "localhost", "::1"):
            loopback_hosts.append((host, pid))
        else:
            unsafe_hosts.append((host, pid))

    if unsafe_hosts:
        detail = ", ".join(
            f"{host} (PID {pid})" for host, pid in unsafe_hosts
        )
        report.fail(
            "Port 8000 binding",
            f"uvicorn is configured with --host {detail}; "
            "it must be 127.0.0.1 only",
        )
        return

    addresses = {address for address, _pid in listeners}
    # Anything that is not explicitly IPv4/IPv6 loopback is a problem.
    # The old check only looked for 0.0.0.0/[::], which would have missed
    # a listener bound to one specific LAN address.
    loopback_addresses = {"127.0.0.1:8000", "[::1]:8000"}
    unsafe_addresses = [
        address for address in addresses if address not in loopback_addresses
    ]
    if unsafe_addresses:
        pids = ", ".join(sorted({pid for _address, pid in listeners}))
        report.fail(
            "Port 8000 binding",
            f"listening on {', '.join(sorted(unsafe_addresses))} (PID {pids}); "
            "it must be 127.0.0.1 only",
        )
        return

    if loopback_hosts:
        host, pid = loopback_hosts[0]
        listener_detail = (
            f"; socket table: {', '.join(sorted(addresses))}"
            if addresses
            else "; socket table did not report the listener"
        )
        report.ok(
            "Port 8000 binding",
            f"loopback only (uvicorn --host {host}, PID {pid}"
            f"{listener_detail})",
        )
        return

    if listeners:
        pids = ", ".join(sorted({pid for _address, pid in listeners}))
        report.ok(
            "Port 8000 binding",
            f"loopback only ({', '.join(sorted(addresses))}; PID {pids})",
        )
        return

    if backend_up:
        report.warn(
            "Port 8000 binding",
            "the backend answered on 127.0.0.1:8000, but Windows did not "
            "report the listener or the uvicorn process; binding could not "
            "be confirmed",
        )
    else:
        report.fail("Port 8000", "nothing is listening")


def _check_disk(report: Report):
    try:
        usage = shutil.disk_usage(str(PROJECT_ROOT))
    except OSError as exc:
        report.warn("Disk space", f"could not read: {exc}")
        return
    free = usage.free
    detail = f"{_format_bytes(free)} free of {_format_bytes(usage.total)}"
    if free < MIN_FREE_DISK_FAIL:
        report.fail("Disk space", detail + " - below 1 GB, the database may stop working")
    elif free < MIN_FREE_DISK_WARN:
        report.warn("Disk space", detail + " - below 5 GB, plan a cleanup")
    else:
        report.ok("Disk space", detail)


def _check_database(report: Report, config):
    if config is None:
        return
    db_path = Path(config.DB_PATH)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    if not db_path.exists():
        report.fail("Database", f"missing at {db_path}")
        return

    size = _format_bytes(db_path.stat().st_size)
    try:
        connection = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=10
        )
        try:
            quick = connection.execute("PRAGMA quick_check").fetchone()[0]
            users = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        finally:
            connection.close()
    except Exception as exc:
        report.fail("Database", f"could not open or check it: {exc}")
        return

    if quick == "ok":
        report.ok("Database", f"{size}, quick_check ok, {users} account(s)")
    else:
        report.fail("Database", f"quick_check returned: {quick}")
        return

    try:
        from backend.core.audit import verify_audit_chain

        result = verify_audit_chain()
    except Exception as exc:
        report.warn("Audit hash chain", f"could not verify: {exc}")
        return

    if result.get("valid"):
        report.ok(
            "Audit hash chain",
            f"{result.get('checked', 0)} entries verified",
        )
    elif result.get("broken_at") in KNOWN_AUDIT_BREAKS:
        report.warn(
            "Audit hash chain",
            f"known pre-existing break at entry {result.get('broken_at')} "
            "(documented; history is deliberately not rewritten)",
        )
    else:
        report.fail(
            "Audit hash chain",
            f"unexpected break at entry {result.get('broken_at')}",
        )


def _check_backups(report: Report):
    backup_dir = PROJECT_ROOT / "backups"
    if not backup_dir.is_dir():
        report.fail("Backups", "the backups/ folder does not exist")
        return

    archives = sorted(
        backup_dir.glob("cybertob_backup_*.zip.enc"),
        key=lambda path: path.stat().st_mtime,
    )
    plaintext = [
        path.name
        for path in backup_dir.iterdir()
        if path.is_file()
        and path.name.startswith("cybertob_")
        and (path.name.endswith(".zip") or path.name.endswith(".db"))
    ]
    if plaintext:
        report.fail(
            "Plaintext backups",
            "found readable artifacts: " + ", ".join(sorted(plaintext)),
        )
    else:
        report.ok("Plaintext backups", "none found")

    leftovers = [
        path.name
        for path in backup_dir.iterdir()
        if path.is_file() and path.name.startswith(".cybertob_")
    ]
    if leftovers:
        report.warn(
            "Backup temp files",
            f"{len(leftovers)} leftover file(s); the next backup run cleans them",
        )

    if not archives:
        report.fail("Encrypted backups", "no cybertob_backup_*.zip.enc archive found")
        return

    newest = archives[-1]
    age_hours = max(
        0.0,
        (datetime.now(timezone.utc).timestamp() - newest.stat().st_mtime) / 3600,
    )
    detail = (
        f"{newest.name} ({_format_bytes(newest.stat().st_size)}, "
        f"{age_hours:.1f}h old, {len(archives)} archive(s))"
    )
    if age_hours > BACKUP_FAIL_HOURS:
        report.fail(
            "Encrypted backups",
            detail
            + " - too old; run py scripts/backup_db.py now (the daily task "
            "can skip on battery)",
        )
    elif age_hours > BACKUP_WARN_HOURS:
        report.warn(
            "Encrypted backups",
            detail
            + " - older than 36h; run py scripts/backup_db.py (the daily "
            "task can skip on battery)",
        )
    else:
        report.ok("Encrypted backups", detail)


def _check_tasks(report: Report):
    try:
        data = json.loads(_powershell(_TASK_SCRIPT))
    except Exception as exc:
        report.warn("Scheduled tasks", f"could not read them: {exc}")
        return

    if isinstance(data, dict):
        data = [data]
    if not data:
        report.warn("Scheduled tasks", "no task information returned")
        return

    for task in data:
        name = task.get("name", "unknown")
        if not task.get("found"):
            report.fail(f"Scheduled task: {name}", "not found")
            continue

        state = task.get("state", "")
        last_result = int(task.get("last_result") or 0)
        last_run = task.get("last_run") or "never"
        next_run = task.get("next_run") or "no next run"
        detail = f"{state}, last result {last_result}, last run {last_run}, next {next_run}"

        if state not in ("Ready", "Running"):
            report.fail(f"Scheduled task: {name}", detail)
        elif last_result == 267011:
            report.warn(f"Scheduled task: {name}", detail + " (never run)")
        elif last_result not in (0, 267009):
            report.fail(f"Scheduled task: {name}", detail)
        else:
            report.ok(f"Scheduled task: {name}", detail)

        if task.get("disallow_battery") or task.get("stop_battery"):
            report.warn(
                f"Scheduled task power: {name}",
                "skips or stops on battery; an Administrator fix can correct this",
            )
        if not task.get("start_when_available"):
            report.warn(
                f"Scheduled task catch-up: {name}",
                "StartWhenAvailable is off, so a missed run stays missed",
            )
        if name in ("Cybertob Database Backup", "Cybertob Token Cleanup"):
            if not task.get("working_dir"):
                report.fail(
                    f"Scheduled task working directory: {name}",
                    "empty; the script resolves paths from the CWD and will fail",
                )


def _check_ollama(report: Report, config):
    if config is None:
        return
    base = config.OLLAMA_URL.rstrip("/")
    try:
        response = _http_get(f"{base}/api/tags", timeout=5.0)
        response.raise_for_status()
        names = [
            item.get("name", "")
            for item in response.json().get("models", [])
            if item.get("name")
        ]
    except Exception as exc:
        report.fail("Ollama", f"not reachable at {base}: {exc}")
        return

    model = config.OLLAMA_MODEL
    base_model = model.split(":")[0]
    present = model in names or any(
        name == base_model or name.startswith(base_model + ":") for name in names
    )
    if present:
        report.ok("Ollama", f"{model} is installed ({len(names)} model(s) available)")
    else:
        report.fail(
            "Ollama",
            f"model {model} is not installed; run: ollama pull {model}",
        )


def _check_searxng(report: Report, config):
    if config is None or not config.SEARXNG_URL:
        report.warn("Web search", "SEARXNG_URL is empty; web search is disabled")
        return
    url = config.SEARXNG_URL.rstrip("/")
    try:
        response = _http_get(url, timeout=5.0)
        if response.status_code < 500:
            report.ok("SearXNG", f"reachable at {url} (HTTP {response.status_code})")
        else:
            report.warn(
                "SearXNG",
                f"reachable but returned HTTP {response.status_code}; web search may fail",
            )
    except Exception as exc:
        report.warn(
            "SearXNG",
            f"not reachable at {url}: {exc} - chat still works, search will fail",
        )


def _check_logs(report: Report):
    data_dir = PROJECT_ROOT / "backend" / "data"
    for name, limit in (
        ("cybertob.log", 20 * 1024 * 1024),
        ("watchdog.log", 2 * 1024 * 1024),
    ):
        path = data_dir / name
        if not path.exists():
            report.warn(name, "not found")
            continue
        size = path.stat().st_size
        if size > limit:
            report.warn(name, f"{_format_bytes(size)} - larger than expected")
        else:
            report.ok(name, _format_bytes(size))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only health check for the Cybertob deployment."
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="skip the public cybertob.com checks (local checks still run)",
    )
    args = parser.parse_args()

    os.chdir(PROJECT_ROOT)
    print(f"Cybertob doctor - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 62)

    report = Report()
    config = _check_config(report)
    backend_up = _check_health(report, offline=args.offline)
    _check_public_security_headers(report, offline=args.offline, config=config)
    _check_port(report, backend_up)
    _check_disk(report)
    _check_database(report, config)
    _check_backups(report)
    _check_tasks(report)
    _check_ollama(report, config)
    _check_searxng(report, config)
    _check_logs(report)
    return report.summary()


if __name__ == "__main__":
    sys.exit(main())
