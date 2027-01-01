"""Regression tests for the Tier 3 reliability/operations work.

These cover the pieces that are easy to break silently:

  * the watchdog log stays bounded instead of growing forever
  * backups use SQLite's online backup API, not a live-file copy
  * the chat UI discloses that Cybertob is an AI and no longer claims
    that absolutely everything stays on the machine
  * the doctor returns a failing exit code only when something is wrong
  * the doctor's port check survives Windows' intermittent empty
    netstat output and reads the real uvicorn --host argument
"""

import importlib.util
import re
import sqlite3
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_script(module_name: str, relative_path: str):
    path = PROJECT_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_frontend(name: str) -> str:
    return (PROJECT_ROOT / "frontend" / name).read_text(encoding="utf-8")


# ── Watchdog log retention ─────────────────────────────────────────────


def test_watchdog_log_is_trimmed_when_too_large(tmp_path):
    from backend.core.retention import cleanup_watchdog_log

    log_path = tmp_path / "watchdog.log"
    log_path.write_text(
        "".join(f"line {index}\n" for index in range(10)),
        encoding="utf-8",
    )

    dropped = cleanup_watchdog_log(
        str(log_path), max_bytes=10, keep_lines=3
    )

    assert dropped == 7
    remaining = log_path.read_text(encoding="utf-8").splitlines()
    assert remaining == ["line 7", "line 8", "line 9"]
    assert not (tmp_path / "watchdog.log.tmp").exists()


def test_watchdog_log_is_untouched_when_small(tmp_path):
    from backend.core.retention import cleanup_watchdog_log

    log_path = tmp_path / "watchdog.log"
    original = "one\ntwo\nthree\n"
    log_path.write_text(original, encoding="utf-8")

    dropped = cleanup_watchdog_log(
        str(log_path), max_bytes=1024, keep_lines=10
    )

    assert dropped == 0
    assert log_path.read_text(encoding="utf-8") == original


def test_daily_retention_run_includes_watchdog_log(monkeypatch):
    import backend.core.retention as retention

    monkeypatch.setattr(retention, "cleanup_expired_search_cache", lambda: 0)
    monkeypatch.setattr(retention, "cleanup_knowledge_base", lambda: 0)
    monkeypatch.setattr(retention, "cleanup_verification_results", lambda: 0)
    monkeypatch.setattr(retention, "cleanup_message_usage", lambda: 0)
    monkeypatch.setattr(retention, "cleanup_watchdog_log", lambda: 5)
    monkeypatch.setattr(retention, "cleanup_log_files", lambda: 0)

    result = retention.run_retention_cleanup()

    assert result["watchdog_log"] == 5
    assert set(result) == {
        "search_cache",
        "knowledge_base",
        "verification_results",
        "message_usage",
        "watchdog_log",
        "log_bytes",
    }


# ── SQLite backup snapshot ─────────────────────────────────────────────


def test_snapshot_database_copies_a_consistent_image(tmp_path):
    backup_db = _load_script("backup_db_under_test", "scripts/backup_db.py")

    source = tmp_path / "source.db"
    destination = tmp_path / "snapshot.db"

    connection = sqlite3.connect(source)
    try:
        # WAL mode is what the live server uses during normal operation.
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO items (value) VALUES (?)",
            [("alpha",), ("beta",), ("gamma",)],
        )
        connection.commit()
    finally:
        connection.close()

    backup_db._snapshot_database(str(source), str(destination))

    snapshot = sqlite3.connect(destination)
    try:
        rows = snapshot.execute(
            "SELECT value FROM items ORDER BY id"
        ).fetchall()
        assert rows == [("alpha",), ("beta",), ("gamma",)]
        assert snapshot.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        snapshot.close()


def test_backup_script_uses_the_online_backup_api():
    source = (
        PROJECT_ROOT / "scripts" / "backup_db.py"
    ).read_text(encoding="utf-8")

    assert "source.backup(destination)" in source
    # The old live-file copy must not come back.
    assert "zf.write(DB_PATH" not in source


# ── Chat UI disclosure and honest storage wording ─────────────────────


def test_chat_ui_has_a_persistent_ai_disclosure():
    html = _read_frontend("index.html")
    app_js = _read_frontend("app.js")

    assert 'class="ai-disclosure"' in html
    assert "Cybertob is an AI assistant and can be wrong" in html
    assert "How your data is handled" in html
    assert 'href="/privacy"' in html

    # The disclosure must also be present in the empty state that
    # app.js injects after a history reset.
    assert "Cybertob is an AI assistant and can be wrong" in app_js


def test_chat_ui_no_longer_claims_everything_stays_on_the_machine():
    html = _read_frontend("index.html")
    app_js = _read_frontend("app.js")

    assert "stays on this machine" not in html
    assert "stays on this machine" not in app_js
    assert "Your conversation is stored on this laptop" in html
    assert "Your conversation is stored on this laptop" in app_js


def test_ai_disclosure_has_styles():
    css = _read_frontend("style.css")
    assert ".ai-disclosure" in css
    assert ".ai-disclosure a" in css


def test_frontend_cache_bust_versions_move_together():
    html = _read_frontend("index.html")
    style_version = re.search(
        r"/static/style\.css\?v=([0-9A-Za-z]+)", html
    )
    app_version = re.search(r"/static/app\.js\?v=([0-9A-Za-z]+)", html)

    assert style_version, "style.css is missing its ?v= cache-bust"
    assert app_version, "app.js is missing its ?v= cache-bust"
    assert style_version.group(1) == app_version.group(1)


# ── Doctor diagnostics ─────────────────────────────────────────────────


def test_doctor_report_exit_code_is_zero_with_warnings_only(capsys):
    doctor = _load_script("doctor_report_warn_test", "scripts/doctor.py")
    report = doctor.Report()
    report.ok("working")
    report.warn("worth fixing")

    assert report.summary() == 0
    output = capsys.readouterr().out
    assert "1 OK" in output
    assert "1 warning(s)" in output
    assert "0 failure(s)" in output


def test_doctor_report_exit_code_is_one_with_a_failure(capsys):
    doctor = _load_script("doctor_report_fail_test", "scripts/doctor.py")
    report = doctor.Report()
    report.ok("working")
    report.fail("broken")

    assert report.summary() == 1
    output = capsys.readouterr().out
    assert "Fix the failures above" in output


@pytest.mark.parametrize(
    ("command_line", "expected"),
    [
        (
            "python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000",
            "127.0.0.1",
        ),
        (
            'python -m uvicorn backend.main:app --host "0.0.0.0" --port 8000',
            "0.0.0.0",
        ),
        (
            "python -m uvicorn backend.main:app --host=127.0.0.1 --port=8000",
            "127.0.0.1",
        ),
        ("python -m uvicorn backend.main:app --port 8000", None),
    ],
)
def test_doctor_reads_the_uvicorn_host_argument(command_line, expected):
    doctor = _load_script("doctor_argument_test", "scripts/doctor.py")
    assert doctor._argument(command_line, "host") == expected


def test_doctor_port_check_retries_empty_netstat_output(monkeypatch):
    doctor = _load_script("doctor_netstat_test", "scripts/doctor.py")
    calls = []

    class Result:
        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(arguments, **_kwargs):
        calls.append(arguments)
        if len(calls) == 1:
            return Result("")
        return Result(
            "  TCP    127.0.0.1:8000    0.0.0.0:0    LISTENING    4321\n"
        )

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)

    assert doctor._listening_on(8000) == [("127.0.0.1:8000", "4321")]
    assert len(calls) == 2


class _FakeHeaders:
    def __init__(self, policies):
        self._policies = list(policies)

    def get_list(self, key):
        return list(self._policies) if key == "content-security-policy" else []


class _FakeResponse:
    def __init__(self, policies):
        self.status_code = 200
        self.headers = _FakeHeaders(policies)


def test_doctor_flags_a_duplicate_public_csp_header(monkeypatch):
    doctor = _load_script("doctor_csp_duplicate_test", "scripts/doctor.py")
    monkeypatch.setattr(
        doctor,
        "_http_get",
        lambda url, timeout=10.0: _FakeResponse(
            [
                "default-src 'self'; script-src 'self' 'nonce-abc'",
                "default-src 'self'; object-src 'none'; upgrade-insecure-requests;",
            ]
        ),
    )

    report = doctor.Report()
    doctor._check_public_security_headers(report, offline=False, config=None)

    assert report.failure_count == 1
    assert report.ok_count == 0


def test_doctor_accepts_a_single_nonce_policy(monkeypatch):
    doctor = _load_script("doctor_csp_single_test", "scripts/doctor.py")
    monkeypatch.setattr(
        doctor,
        "_http_get",
        lambda url, timeout=10.0: _FakeResponse(
            [
                "default-src 'self'; script-src 'self' 'nonce-abc' "
                "https://challenges.cloudflare.com",
            ]
        ),
    )

    class Config:
        TURNSTILE_ENABLED = True

    report = doctor.Report()
    doctor._check_public_security_headers(report, offline=False, config=Config)

    assert report.failure_count == 0
    assert report.ok_count == 1


def test_doctor_skips_public_csp_check_offline():
    doctor = _load_script("doctor_csp_offline_test", "scripts/doctor.py")
    report = doctor.Report()
    doctor._check_public_security_headers(report, offline=True, config=None)
    assert report.failure_count == 0


def test_doctor_port_check_accepts_a_loopback_listener(monkeypatch):
    doctor = _load_script("doctor_loopback_port_test", "scripts/doctor.py")
    monkeypatch.setattr(
        doctor, "_listening_on", lambda port: [("127.0.0.1:8000", "0")]
    )
    monkeypatch.setattr(doctor, "_uvicorn_processes", lambda: [])

    report = doctor.Report()
    doctor._check_port(report, backend_up=True)

    assert report.failure_count == 0
    assert report.ok_count == 1


def test_doctor_port_check_fails_on_a_lan_listener(monkeypatch):
    doctor = _load_script("doctor_lan_port_test", "scripts/doctor.py")
    monkeypatch.setattr(
        doctor, "_listening_on", lambda port: [("192.168.1.5:8000", "123")]
    )
    monkeypatch.setattr(doctor, "_uvicorn_processes", lambda: [])

    report = doctor.Report()
    doctor._check_port(report, backend_up=True)

    assert report.failure_count == 1
    assert report.ok_count == 0



# ── Test-suite log isolation ───────────────────────────────────────────


def test_test_suite_does_not_write_to_the_live_log():
    from backend.core import logger
    from backend.core.config import LOG_FILE

    live_log = (
        PROJECT_ROOT / "backend" / "data" / "cybertob.log"
    ).resolve()
    assert Path(LOG_FILE).resolve() != live_log
    assert Path(logger._LOG_FILE).resolve() == Path(LOG_FILE).resolve()

