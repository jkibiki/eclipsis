#!/usr/bin/env python3
"""Download and restore an encrypted rclone backup into a PostgreSQL database."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path

from scripts.backup_database import BACKUP_PATTERN, backup_time, rclone_environment
from scripts.database_backup_common import backup_remote, load_environment, postgres_environment


logger = logging.getLogger("eclipsis.backup")


def run_rclone(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [os.getenv("RCLONE_BIN", "rclone"), *args],
        check=True,
        capture_output=True,
        text=True,
        env=rclone_environment(),
        timeout=1800,
    )


def latest_backup(remote: str) -> str:
    result = run_rclone("lsf", "--files-only", remote)
    backups = [
        name.strip()
        for name in result.stdout.splitlines()
        if backup_time(name.strip()) is not None
    ]
    if not backups:
        raise RuntimeError("No Eclipsis backups found in the configured rclone remote")
    return max(backups, key=backup_time)


def restore(filename: str | None, database_url: str, remote: str) -> float:
    if filename and (not BACKUP_PATTERN.fullmatch(filename) or backup_time(filename) is None):
        raise ValueError("Backup filename is not a valid Eclipsis backup")
    selected = filename or latest_backup(remote)
    started = time.monotonic()
    pg_args, environment = postgres_environment(database_url)
    with tempfile.TemporaryDirectory(prefix="eclipsis-restore-") as temporary_dir:
        dump_path = Path(temporary_dir) / selected
        run_rclone("copyto", f"{remote}/{selected}", str(dump_path))
        subprocess.run(
            [
                os.getenv("PG_RESTORE_BIN", "pg_restore"),
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                *pg_args,
                str(dump_path),
            ],
            check=True,
            env=environment,
            timeout=3600,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return time.monotonic() - started


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "filename", nargs="?", help="Backup filename; defaults to the newest available backup"
    )
    parser.add_argument(
        "--database-url", help="Target PostgreSQL SQLAlchemy URL (defaults to DATABASE_URL)"
    )
    parser.add_argument("--remote", default=backup_remote())
    return parser.parse_args()


def main() -> int:
    load_environment()
    try:
        from logging_config import configure_logging

        configure_logging(
            environment="production",
            log_to_db=True,
            log_to_console=True,
            log_file="",
        )
    except Exception:
        logging.basicConfig(level=logging.INFO)
    result = 0
    try:
        args = parse_args()
        database_url = args.database_url or os.getenv("DATABASE_URL")
        if not database_url:
            raise ValueError("DATABASE_URL is required")
        selected = args.filename or latest_backup(args.remote)
        elapsed = restore(selected, database_url, args.remote)
        logger.info("Database restore completed: %s (%.1f seconds)", selected, elapsed)
    except Exception as error:
        logger.error("Database restore failed: %s", error)
        result = 1
    finally:
        for handler in logging.getLogger("eclipsis").handlers:
            handler.flush()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
