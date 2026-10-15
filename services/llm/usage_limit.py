"""Persistent daily cap on outbound API calls, checked before each request is sent."""

import os
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from models import ApiUsage
from services.logging_config import get_logger
from .base import ServiceConnectionError, ServiceError


logger = get_logger("web_search")
LIMIT_TIMEZONE = ZoneInfo("America/Los_Angeles")
_table_lock = threading.Lock()
_table_ready = False


class DailyLimitExceededError(ServiceError):
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, "daily_limit", **kwargs)


def _default_session_factory():
    global _table_ready
    from models import SessionLocal, engine

    with _table_lock:
        if not _table_ready:
            ApiUsage.__table__.create(engine, checkfirst=True)
            _table_ready = True
    return SessionLocal


class DailyUsageLimiter:
    """Counts calls per service and Pacific day (Google RPD); ``limit=0`` disables it."""

    def __init__(self, service: str, limit: int, session_factory=None, clock=None) -> None:
        if limit < 0:
            raise ValueError("Daily limit must be >= 0")
        self.service = service
        self.limit = limit
        self.session_factory = session_factory
        self.clock = clock or (lambda: datetime.now(LIMIT_TIMEZONE))

    @classmethod
    def from_env(cls, service: str, variable: str, default: int = 100) -> "DailyUsageLimiter":
        raw = os.getenv(variable, "").strip() or str(default)
        try:
            limit = int(raw)
        except ValueError:
            raise ValueError(f"{variable} must be a non-negative integer") from None
        if limit < 0:
            raise ValueError(f"{variable} must be a non-negative integer")
        return cls(service, limit)

    def reserve(self, component: str) -> int | None:
        """Count one call or raise before it is sent; returns today's count."""
        if self.limit == 0:
            return None
        day = self.clock().astimezone(LIMIT_TIMEZONE).date()
        try:
            count = self._increment(day)
        except SQLAlchemyError as exc:
            raise ServiceConnectionError(
                "Daily usage counter unavailable", component=component,
                cause="Licznik zapytań w bazie niedostępny; zapytanie nie zostało wysłane",
            ) from exc
        if count is None:
            logger.warning("Daily API limit reached", extra={
                "action": "daily_limit",
                "context": {"service": self.service, "limit": self.limit, "day": day.isoformat()},
            })
            raise DailyLimitExceededError(
                f"Daily limit of {self.limit} {self.service} requests reached for {day}",
                component=component,
                cause=f"Wykorzystano dzienny limit {self.limit} zapytań; "
                      "odnowi się o północy czasu pacyficznego (America/Los_Angeles)",
            )
        return count

    def current_count(self) -> int | None:
        """Return this service's count for the current Pacific day, if readable."""
        if self.limit == 0:
            return 0
        day = self.clock().astimezone(LIMIT_TIMEZONE).date()
        try:
            factory = self.session_factory or _default_session_factory()
            with factory() as session:
                return session.execute(
                    select(ApiUsage.count).where(
                        ApiUsage.service == self.service, ApiUsage.day == day,
                    )
                ).scalar_one_or_none() or 0
        except SQLAlchemyError:
            return None

    def _increment(self, day) -> int | None:
        factory = self.session_factory or _default_session_factory()
        table = ApiUsage.__table__
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with factory() as session:
            dialect = session.get_bind().dialect.name
            insert = postgresql_insert if dialect == "postgresql" else sqlite_insert
            statement = insert(table).values(
                service=self.service, day=day, count=1, updated_at=now,
            ).on_conflict_do_update(
                index_elements=[table.c.service, table.c.day],
                set_={"count": table.c.count + 1, "updated_at": now},
                where=table.c.count < self.limit,
            ).returning(table.c.count)
            # No returned row means the conflicting row is already at the limit.
            count = session.execute(statement).scalar_one_or_none()
            session.commit()
        return count
