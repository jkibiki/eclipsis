#!/usr/bin/env python3
"""Create a compressed PostgreSQL custom-format backup and store it in rclone."""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import re
import selectors
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from scripts.database_backup_common import (
    backup_remote,
    load_environment,
    postgres_environment,
)


BACKUP_PATTERN = re.compile(r"^eclipsis-backup-(\d{4}-\d{2}-\d{2}_\d{6})\.sql\.gz$")
DEFAULT_MAX_BYTES = 1024**3
DEFAULT_MIN_FREE_BYTES = 4 * 1024**3
logger = logging.getLogger("eclipsis.backup")


def backup_time(filename: str) -> datetime | None:
    match = BACKUP_PATTERN.fullmatch(filename)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d_%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def retained_backups(
    filenames: list[str],
    daily_count: int = 7,
    weekly_count: int = 4,
    monthly_count: int = 12,
) -> set[str]:
    dated = sorted(
        ((backup_time(name), name) for name in filenames),
        key=lambda item: item[0] or datetime.min.replace(tzinfo=timezone.utc),
    )
    dated = [(timestamp, name) for timestamp, name in dated if timestamp is not None]
    keep = {name for _, name in dated[-daily_count:]} if daily_count else set()

    sundays = [(timestamp, name) for timestamp, name in dated if timestamp.weekday() == 6]
    if weekly_count:
        keep.update(name for _, name in sundays[-weekly_count:])

    first_by_month: dict[tuple[int, int], tuple[datetime, str]] = {}
    for timestamp, name in dated:
        first_by_month.setdefault((timestamp.year, timestamp.month), (timestamp, name))
    recent_months = sorted(first_by_month)[-monthly_count:] if monthly_count else []
    keep.update(first_by_month[month][1] for month in recent_months)
    return keep


@contextmanager
def backup_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another database backup is already running") from error
        yield


def rclone_environment() -> dict[str, str]:
    environment = os.environ.copy()
    config_path = os.getenv("RCLONE_CONFIG")
    if config_path:
        environment["RCLONE_CONFIG"] = str(Path(config_path).expanduser())
    return environment


def run_rclone(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [os.getenv("RCLONE_BIN", "rclone"), *args],
        check=True,
        capture_output=True,
        text=True,
        env=rclone_environment(),
        timeout=1800,
    )


def upload_and_verify(path: Path, remote: str) -> None:
    remote_path = f"{remote}/{path.name}"
    run_rclone("copyto", str(path), remote_path)
    run_rclone("check", "--one-way", str(path), remote_path)


def prune_remote(remote: str, daily_count: int, weekly_count: int, monthly_count: int) -> None:
    result = run_rclone("lsf", "--files-only", remote)
    filenames = [line.strip() for line in result.stdout.splitlines()]
    retained = retained_backups(filenames, daily_count, weekly_count, monthly_count)
    for filename in filenames:
        if backup_time(filename) is not None and filename not in retained:
            run_rclone("deletefile", f"{remote}/{filename}")


def stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def create_dump(
    path: Path,
    database_url: str,
    max_bytes: int,
    min_free_bytes: int,
    timeout_seconds: int = 3600,
) -> None:
    temporary_path = path.with_name(path.name + ".partial")
    pg_args, environment = postgres_environment(database_url)
    command = [
        os.getenv("PG_DUMP_BIN", "pg_dump"),
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        *pg_args,
    ]
    started = time.monotonic()
    process = None
    try:
        temporary_path.unlink(missing_ok=True)
        with temporary_path.open("xb") as output:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment
            )
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if time.monotonic() - started > timeout_seconds:
                        stop_process(process)
                        raise RuntimeError("pg_dump exceeded its time limit")
                    events = selector.select(timeout=0.5)
                    if not events:
                        free_bytes = shutil.disk_usage(path.parent).free
                        if free_bytes < min_free_bytes:
                            stop_process(process)
                            raise RuntimeError(
                                "Free disk space fell below BACKUP_MIN_FREE_BYTES"
                            )
                        continue
                    chunk = os.read(process.stdout.fileno(), 1024 * 1024)
                    if not chunk:
                        break
                    if output.tell() + len(chunk) > max_bytes:
                        stop_process(process)
                        raise RuntimeError("Database dump exceeded BACKUP_MAX_BYTES")
                    if shutil.disk_usage(path.parent).free - len(chunk) < min_free_bytes:
                        stop_process(process)
                        raise RuntimeError(
                            "Free disk space fell below BACKUP_MIN_FREE_BYTES"
                        )
                    output.write(chunk)
                output.flush()
            process.stdout.close()
            try:
                process.wait(
                    timeout=max(0.1, timeout_seconds - (time.monotonic() - started))
                )
            except subprocess.TimeoutExpired:
                stop_process(process)
                raise RuntimeError("pg_dump exceeded its time limit")
        if process.returncode:
            raise RuntimeError(f"pg_dump failed with exit code {process.returncode}")
        if shutil.disk_usage(temporary_path.parent).free < min_free_bytes:
            raise RuntimeError("Free disk space fell below BACKUP_MIN_FREE_BYTES")
        temporary_path.replace(path)
    except Exception:
        if process is not None:
            stop_process(process)
            if process.stdout:
                process.stdout.close()
        temporary_path.unlink(missing_ok=True)
        raise


def perform_backup(args: argparse.Namespace) -> str:
    database_url = args.database_url or os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError("DATABASE_URL is required")
    if args.max_bytes <= 0 or args.min_free_bytes < 0:
        raise ValueError("Backup size limits must be positive (minimum free space may be zero)")
    if min(args.daily_retention, args.weekly_retention, args.monthly_retention) < 1:
        raise ValueError("All backup retention counts must be at least one")

    backup_dir = Path(args.backup_dir).expanduser()
    backup_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = args.max_bytes
    min_free_bytes = args.min_free_bytes

    remote = backup_remote()
    with backup_lock(backup_dir / ".backup.lock"):
        for partial in backup_dir.glob("*.sql.gz.partial"):
            if (
                partial.is_file()
                and backup_time(partial.name.removesuffix(".partial")) is not None
            ):
                partial.unlink()
        if shutil.disk_usage(backup_dir).free < min_free_bytes:
            raise RuntimeError("Not enough free disk space to start a database backup")
        pending = sorted(
            path for path in backup_dir.iterdir()
            if path.is_file() and backup_time(path.name) is not None
        )
        if sum(path.stat().st_size for path in pending) > max_bytes:
            raise RuntimeError("Pending local backups exceed BACKUP_MAX_BYTES")
        for path in pending:
            upload_and_verify(path, remote)
            path.unlink()

        now = datetime.now(timezone.utc)
        filename = f"eclipsis-backup-{now:%Y-%m-%d_%H%M%S}.sql.gz"
        path = backup_dir / filename
        create_dump(path, database_url, max_bytes, min_free_bytes)
        upload_and_verify(path, remote)
        path.unlink()
        prune_remote(
            remote,
            args.daily_retention,
            args.weekly_retention,
            args.monthly_retention,
        )
        return filename


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="PostgreSQL SQLAlchemy URL (defaults to DATABASE_URL)")
    parser.add_argument(
        "--backup-dir",
        default=os.getenv("BACKUP_DIR", "/var/tmp/eclipsis-backups"),
    )
    parser.add_argument(
        "--max-bytes", type=int,
        default=int(os.getenv("BACKUP_MAX_BYTES", DEFAULT_MAX_BYTES)),
    )
    parser.add_argument(
        "--min-free-bytes", type=int,
        default=int(os.getenv("BACKUP_MIN_FREE_BYTES", DEFAULT_MIN_FREE_BYTES)),
    )
    parser.add_argument(
        "--daily-retention", type=int, default=int(os.getenv("BACKUP_DAILY_RETENTION", "7"))
    )
    parser.add_argument(
        "--weekly-retention", type=int, default=int(os.getenv("BACKUP_WEEKLY_RETENTION", "4"))
    )
    parser.add_argument(
        "--monthly-retention", type=int, default=int(os.getenv("BACKUP_MONTHLY_RETENTION", "12"))
    )
    return parser.parse_args()


def main() -> int:
    load_environment()
    try:
        from logging_config import configure_logging

        configure_logging(
            environment="production",
            log_to_db=True,
            log_to_console=False,
            log_file="",
        )
    except Exception:
        logging.basicConfig(level=logging.INFO)
    result = 0
    try:
        logger.info("Database backup started")
        filename = perform_backup(parse_args())
        logger.info("Database backup uploaded and verified: %s", filename)
    except Exception as error:
        logger.error("Database backup failed: %s", error)
        print("Database backup failed; inspect protected host logs.", file=sys.stderr)
        result = 1
    finally:
        for handler in logging.getLogger("eclipsis").handlers:
            handler.flush()
    return result


if __name__ == "__main__":
    sys.exit(main())
