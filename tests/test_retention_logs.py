"""Bounded log retention used by the daily cleanup task."""

import os

import backend.core.retention as retention


def _make_logs(root):
    data_dir = root / "backend" / "data"
    data_dir.mkdir(parents=True)
    files = {
        "cybertob.log.1": b"old rotation\n" * 100,
        "watchdog.log": b"watchdog line\n" * 100,
        "watchdog_out.log": b"out line\n" * 100,
        "cybertob.log": b"application line\n" * 100,
    }
    for name, content in files.items():
        (data_dir / name).write_bytes(content)
    return data_dir


def test_cleanup_log_files_removes_rotations_then_trims(tmp_path, monkeypatch):
    monkeypatch.setattr(retention, "_PROJECT_ROOT", str(tmp_path))
    data_dir = _make_logs(tmp_path)

    # Roughly 1 MB is far larger than the fixture; nothing should be removed.
    assert retention.cleanup_log_files(total_max_mb=1) == 0
    assert (data_dir / "cybertob.log.1").exists()

    # 1,800 bytes: the rotation is disposable, so it goes first.
    removed = retention.cleanup_log_files(total_max_mb=0.0017)
    assert removed >= 1000
    assert not (data_dir / "cybertob.log.1").exists()
    assert (data_dir / "cybertob.log").exists()

    # A tiny budget trims active files but never deletes the live log.
    retention.cleanup_log_files(total_max_mb=0.0005)
    total = sum(
        os.path.getsize(data_dir / name)
        for name in ("cybertob.log", "watchdog.log", "watchdog_out.log")
    )
    assert total <= 524
    assert (data_dir / "cybertob.log").exists()


def test_zero_budget_disables_log_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(retention, "_PROJECT_ROOT", str(tmp_path))
    data_dir = _make_logs(tmp_path)
    assert retention.cleanup_log_files(total_max_mb=0) == 0
    assert (data_dir / "cybertob.log.1").exists()
