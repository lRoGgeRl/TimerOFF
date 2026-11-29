"""Тесты лога докачки: событие всегда, сводка не чаще 60 с, ротация .log -> .log.1."""

from __future__ import annotations

from pathlib import Path

from core.download_log import LOG_MAX_BYTES, DownloadLog


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def test_event_is_written_every_time(tmp_path: Path) -> None:
    log = DownloadLog(tmp_path / "download.log")
    for index in range(5):
        log.event(f"event {index}", float(index))
    path = tmp_path / "download.log"
    assert len(_lines(path)) == 5


def test_summary_throttled_to_once_per_interval(tmp_path: Path) -> None:
    path = tmp_path / "download.log"
    log = DownloadLog(path)
    log.summary(0.0, active=True, mbps=1.0, quiet_elapsed=0.0, per_adapter=[])
    log.summary(30.0, active=True, mbps=1.0, quiet_elapsed=30.0, per_adapter=[])
    log.summary(59.0, active=True, mbps=1.0, quiet_elapsed=59.0, per_adapter=[])
    assert len(_lines(path)) == 1
    log.summary(60.0, active=True, mbps=1.0, quiet_elapsed=60.0, per_adapter=[])
    assert len(_lines(path)) == 2


def test_event_does_not_reset_summary_interval(tmp_path: Path) -> None:
    path = tmp_path / "download.log"
    log = DownloadLog(path)
    log.summary(0.0, active=True, mbps=1.0, quiet_elapsed=0.0, per_adapter=[])
    log.event("noise", 10.0)
    log.summary(20.0, active=True, mbps=1.0, quiet_elapsed=20.0, per_adapter=[])
    assert len(_lines(path)) == 2


def test_rotation_moves_oversized_file_and_overwrites_backup(tmp_path: Path) -> None:
    path = tmp_path / "download.log"
    backup = tmp_path / "download.log.1"

    path.write_bytes(b"x" * (LOG_MAX_BYTES + 10))
    log = DownloadLog(path)
    log.event("after first rotation", 1.0)
    assert backup.exists()
    assert backup.stat().st_size == LOG_MAX_BYTES + 10
    assert "after first rotation" in path.read_text(encoding="utf-8")

    path.write_bytes(b"y" * (LOG_MAX_BYTES + 5))
    log.event("after second rotation", 2.0)
    assert backup.stat().st_size == LOG_MAX_BYTES + 5
    assert "after second rotation" in path.read_text(encoding="utf-8")
