from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from sqlalchemy.engine import URL

from scripts import backup_database, restore_database
from scripts.database_backup_common import backup_remote, postgres_environment


def filename(timestamp: datetime) -> str:
    return f"eclipsis-backup-{timestamp:%Y-%m-%d_%H%M%S}.sql.gz"


def test_retention_keeps_daily_weekly_and_monthly_union():
    first_day = datetime(2024, 1, 1, tzinfo=timezone.utc)
    backups = [filename(first_day + timedelta(days=day)) for day in range(500)]

    keep = backup_database.retained_backups(backups)
    retained_dates = sorted(backup_database.backup_time(name) for name in keep)

    assert 19 <= len(keep) <= 23
    assert len({date.date() for date in retained_dates}) == len(keep)
    assert sum(date.weekday() == 6 for date in retained_dates) >= 4
    assert len({(date.year, date.month) for date in retained_dates}) >= 12
    assert backup_database.retained_backups(["unrelated.sql", "eclipsis-backup-2024-02-30_000000.sql.gz"]) == set()


def test_postgres_url_credentials_stay_out_of_command_arguments(monkeypatch):
    monkeypatch.setenv("PGPASSWORD", "unit-test-value")
    url = URL.create(
        "postgresql+psycopg",
        username="backup-user",
        host="127.0.0.1",
        port=5433,
        database="eclipsis",
        query={"sslmode": "require"},
    )
    args, environment = postgres_environment(
        url.render_as_string(hide_password=False)
    )

    assert "unit-test-value" not in " ".join(args)
    assert args == [
        "--host", "127.0.0.1", "--port", "5433", "--username", "backup-user",
        "--dbname", "eclipsis",
    ]
    assert environment["PGPASSWORD"] == "unit-test-value"
    assert environment["PGSSLMODE"] == "require"


def test_postgres_url_must_be_postgresql():
    with pytest.raises(ValueError, match="PostgreSQL"):
        postgres_environment("sqlite:///not-a-postgres-database")


def test_backup_remote_defaults_to_plain_onedrive(monkeypatch):
    monkeypatch.delenv("RCLONE_REMOTE", raising=False)

    assert backup_remote() == "eclipsis-onedrive:EclipsisBackup"


def test_upload_verifies_remote_copy(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(backup_database, "run_rclone", lambda *args: calls.append(args))
    dump = tmp_path / "eclipsis-backup-2025-01-01_030000.sql.gz"

    backup_database.upload_and_verify(dump, "eclipsis-onedrive:EclipsisBackup")

    assert calls == [
        ("copyto", str(dump), f"eclipsis-onedrive:EclipsisBackup/{dump.name}"),
        ("check", "--one-way", str(dump), "eclipsis-onedrive:EclipsisBackup"),
    ]


def test_create_dump_streams_with_custom_format_and_limit(monkeypatch, tmp_path):
    fake_pg_dump = tmp_path / "pg_dump"
    captured_args = tmp_path / "args.txt"
    fake_pg_dump.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"from pathlib import Path; Path({str(captured_args)!r}).write_text(' '.join(sys.argv[1:]))\n"
        "sys.stdout.buffer.write(b'custom archive')\n"
    )
    fake_pg_dump.chmod(0o700)
    monkeypatch.setenv("PG_DUMP_BIN", str(fake_pg_dump))
    path = tmp_path / "backup.sql.gz"

    backup_database.create_dump(
        path,
        "postgresql+psycopg://backup-user@localhost/eclipsis",
        max_bytes=100,
        min_free_bytes=1,
    )

    assert path.read_bytes() == b"custom archive"
    assert "--format=custom" in captured_args.read_text()


def test_create_dump_aborts_and_removes_oversized_output(monkeypatch, tmp_path):
    fake_pg_dump = tmp_path / "pg_dump"
    fake_pg_dump.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write(b'archive too large')\n"
    )
    fake_pg_dump.chmod(0o700)
    monkeypatch.setenv("PG_DUMP_BIN", str(fake_pg_dump))
    path = tmp_path / "backup.sql.gz"

    with pytest.raises(RuntimeError, match="BACKUP_MAX_BYTES"):
        backup_database.create_dump(
            path,
            "postgresql+psycopg://backup-user@localhost/eclipsis",
            max_bytes=5,
            min_free_bytes=1,
        )

    assert not path.exists()


def test_create_dump_removes_incomplete_archive_on_pg_dump_failure(monkeypatch, tmp_path):
    fake_pg_dump = tmp_path / "pg_dump"
    fake_pg_dump.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write(b'incomplete')\nsys.exit(3)\n"
    )
    fake_pg_dump.chmod(0o700)
    monkeypatch.setenv("PG_DUMP_BIN", str(fake_pg_dump))
    path = tmp_path / "backup.sql.gz"

    with pytest.raises(RuntimeError, match="pg_dump failed"):
        backup_database.create_dump(
            path,
            "postgresql+psycopg://backup-user@localhost/eclipsis",
            max_bytes=100,
            min_free_bytes=1,
        )

    assert not path.exists()
    assert not path.with_name(path.name + ".partial").exists()


def test_backup_removes_local_dump_only_after_verified_upload(monkeypatch, tmp_path):
    args = Namespace(
        database_url="postgresql+psycopg://backup-user@localhost/eclipsis",
        backup_dir=str(tmp_path),
        max_bytes=1024,
        min_free_bytes=1,
        daily_retention=7,
        weekly_retention=4,
        monthly_retention=12,
    )
    events = []

    def dump(path, database_url, max_bytes, min_free_bytes):
        path.write_bytes(b"custom-format")
        events.append(("dump", path))

    def upload(path, remote):
        events.append(("upload", path))

    monkeypatch.setattr(backup_database, "create_dump", dump)
    monkeypatch.setattr(backup_database, "upload_and_verify", upload)
    monkeypatch.setattr(backup_database, "prune_remote", lambda *args: events.append(("prune", args)))
    monkeypatch.setattr(
        backup_database.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=10 * 1024**3),
    )

    result = backup_database.perform_backup(args)

    assert backup_database.BACKUP_PATTERN.fullmatch(result)
    assert events[0][0] == "dump"
    assert events[1][0] == "upload"
    assert events[1][1].exists() is False
    assert events[2][0] == "prune"


def test_failed_upload_keeps_local_dump_for_retry(monkeypatch, tmp_path):
    args = Namespace(
        database_url="postgresql+psycopg://backup-user@localhost/eclipsis",
        backup_dir=str(tmp_path),
        max_bytes=1024,
        min_free_bytes=1,
        daily_retention=7,
        weekly_retention=4,
        monthly_retention=12,
    )

    def dump(path, database_url, max_bytes, min_free_bytes):
        path.write_bytes(b"custom-format")

    def fail_upload(path, remote):
        raise RuntimeError("upload failed")

    monkeypatch.setattr(backup_database, "create_dump", dump)
    monkeypatch.setattr(backup_database, "upload_and_verify", fail_upload)
    monkeypatch.setattr(
        backup_database.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=10 * 1024**3),
    )

    with pytest.raises(RuntimeError, match="upload failed"):
        backup_database.perform_backup(args)

    assert len(list(tmp_path.glob("eclipsis-backup-*.sql.gz"))) == 1


def test_backup_lock_rejects_parallel_run(tmp_path):
    lock_path = tmp_path / ".backup.lock"
    with backup_database.backup_lock(lock_path):
        with pytest.raises(RuntimeError, match="already running"):
            with backup_database.backup_lock(lock_path):
                pass


def test_latest_backup_ignores_unrelated_remote_files(monkeypatch):
    monkeypatch.setattr(
        restore_database,
        "run_rclone",
        lambda *args: SimpleNamespace(
            stdout=(
                "readme.txt\n"
                "eclipsis-backup-2025-04-02_030000.sql.gz\n"
                "eclipsis-backup-2025-04-01_030000.sql.gz\n"
            )
        ),
    )

    assert restore_database.latest_backup("eclipsis-onedrive:EclipsisBackup") == (
        "eclipsis-backup-2025-04-02_030000.sql.gz"
    )


def test_prune_deletes_only_expired_matching_backups(monkeypatch):
    backups = [
        filename(datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=day))
        for day in range(20)
    ]
    calls = []
    monkeypatch.setattr(
        backup_database,
        "run_rclone",
        lambda *args: (
            calls.append(args)
            or SimpleNamespace(stdout="\n".join([*backups, "other-user-file.txt"]))
        )
        if args[0] == "lsf"
        else calls.append(args),
    )

    backup_database.prune_remote("eclipsis-onedrive:EclipsisBackup", 2, 1, 1)

    deleted = {call[1].rsplit("/", 1)[-1] for call in calls if call[0] == "deletefile"}
    expected = set(backups) - backup_database.retained_backups(backups, 2, 1, 1)
    assert deleted == expected
    assert all(name in backups for name in deleted)


def test_restore_downloads_and_runs_pg_restore(monkeypatch):
    calls = []

    def rclone(*args):
        calls.append(("rclone", args))
        if args[0] == "copyto":
            Path(args[2]).write_bytes(b"archive")
        return SimpleNamespace(stdout="")

    def pg_restore(command, **kwargs):
        calls.append(("pg_restore", command, kwargs))

    monkeypatch.setattr(restore_database, "run_rclone", rclone)
    monkeypatch.setattr(restore_database.subprocess, "run", pg_restore)
    name = "eclipsis-backup-2025-04-02_030000.sql.gz"

    elapsed = restore_database.restore(
        name,
        "postgresql+psycopg://backup-user@localhost/eclipsis_test",
        "eclipsis-onedrive:EclipsisBackup",
    )

    assert elapsed >= 0
    assert calls[0] == (
        "rclone",
        ("copyto", f"eclipsis-onedrive:EclipsisBackup/{name}", calls[0][1][2]),
    )
    command = calls[1][1]
    assert command[0] == "pg_restore"
    assert "--exit-on-error" in command
    assert "unit-test-value" not in " ".join(command)
    assert not Path(calls[0][1][2]).exists()


def test_restore_rejects_untrusted_filename_before_download(monkeypatch):
    monkeypatch.setattr(
        restore_database,
        "run_rclone",
        lambda *args: pytest.fail("rclone must not be called for an invalid filename"),
    )
    with pytest.raises(ValueError, match="valid Eclipsis backup"):
        restore_database.restore(
            "../unexpected.dump",
            "postgresql+psycopg://backup-user@localhost/eclipsis_test",
            "eclipsis-onedrive:EclipsisBackup",
        )
