"""Shared configuration and PostgreSQL helpers for the backup commands."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import make_url


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def load_environment() -> None:
    load_dotenv(REPOSITORY_ROOT / ".env")


def postgres_environment(database_url: str) -> tuple[list[str], dict[str, str]]:
    """Return safe PostgreSQL CLI arguments and environment from a SQLAlchemy URL."""
    url = make_url(database_url)
    if not url.drivername.startswith("postgresql"):
        raise ValueError("DATABASE_URL must use PostgreSQL")
    if not url.database:
        raise ValueError("DATABASE_URL must specify a database")

    command_args: list[str] = []
    for option, value in (
        ("--host", url.host),
        ("--port", str(url.port) if url.port else None),
        ("--username", url.username),
    ):
        if value:
            command_args.extend((option, value))
    command_args.extend(("--dbname", url.database))

    environment = os.environ.copy()
    if url.password is not None:
        environment["PGPASSWORD"] = url.password
    if url.query.get("sslmode"):
        environment["PGSSLMODE"] = str(url.query["sslmode"])
    environment["PGAPPNAME"] = "eclipsis-backup"
    return command_args, environment


def backup_remote() -> str:
    remote = os.getenv("RCLONE_REMOTE", "eclipsis-onedrive:EclipsisBackup").strip()
    if not remote or ":" not in remote:
        raise ValueError("RCLONE_REMOTE must name an rclone remote and directory")
    return remote.rstrip("/")
