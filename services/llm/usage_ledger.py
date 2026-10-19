"""Persistent Gemini metadata and an operator-defined rolling Search budget."""

import os
import re
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from models import ApiUsage, GeminiUsageEvent
from services.logging_config import request_id
from .base import ServiceError


_table_lock = threading.Lock()
_tables_ready = False
_PURPOSE_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
_search_purpose = ContextVar("gemini_search_purpose", default="ask")


def _validate_purpose(purpose):
    if not isinstance(purpose, str) or not _PURPOSE_PATTERN.fullmatch(purpose):
        raise ValueError("Search purpose must be a lowercase identifier of at most 40 characters")
    return purpose


def current_search_purpose():
    return _search_purpose.get()


@contextmanager
def search_purpose(purpose):
    token = _search_purpose.set(_validate_purpose(purpose))
    try:
        yield
    finally:
        _search_purpose.reset(token)


def _default_session_factory():
    global _tables_ready
    from models import SessionLocal, engine

    with _table_lock:
        if not _tables_ready:
            ApiUsage.__table__.create(engine, checkfirst=True)
            GeminiUsageEvent.__table__.create(engine, checkfirst=True)
            from models import upgrade_gemini_usage_events

            upgrade_gemini_usage_events(engine)
            _tables_ready = True
    return SessionLocal


def response_metadata(payload):
    usage, grounding_counts = {}, {}
    if not isinstance(payload, dict):
        return usage, grounding_counts
    metadata = payload.get("usageMetadata")
    for name, field in (
        ("input", "promptTokenCount"), ("output", "candidatesTokenCount"),
        ("thinking", "thoughtsTokenCount"), ("total", "totalTokenCount"),
        ("cached", "cachedContentTokenCount"),
    ):
        value = metadata.get(field) if isinstance(metadata, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            usage[name] = value
    candidates = payload.get("candidates")
    candidate = candidates[0] if isinstance(candidates, list) and candidates else None
    grounding = candidate.get("groundingMetadata") if isinstance(candidate, dict) else None
    for name, field in (
        ("queries", "webSearchQueries"), ("chunks", "groundingChunks"),
        ("supports", "groundingSupports"),
    ):
        value = grounding.get(field) if isinstance(grounding, dict) else None
        if isinstance(value, list):
            if name != "queries" or all(isinstance(item, str) and item.strip() for item in value):
                grounding_counts[name] = len(value)
    return usage, grounding_counts


class GeminiUsageLedger:
    def __init__(self, session_factory=None, clock=None, limit=4000, reservation=3):
        if (isinstance(limit, bool) or isinstance(reservation, bool)
                or not isinstance(limit, int) or not isinstance(reservation, int)
                or not 1 <= reservation <= limit <= 4000):
            raise ValueError("Search budget must satisfy 1 <= reservation <= limit <= 4000")
        self.session_factory = session_factory
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.limit, self.reservation = limit, reservation

    @classmethod
    def from_env(cls):
        return cls(
            limit=int(os.getenv("GEMINI_SEARCH_30D_LIMIT", "4000")),
            reservation=int(os.getenv("GEMINI_SEARCH_RESERVATION", "3")),
        )

    def _now(self):
        now = self.clock()
        if now.utcoffset() is None:
            raise ValueError("Usage clock must include a timezone")
        return now.astimezone(timezone.utc).replace(tzinfo=None)

    def _factory(self):
        return self.session_factory or _default_session_factory()

    def _lock(self, session, now):
        table = ApiUsage.__table__
        dialect = session.get_bind().dialect.name
        if dialect not in {"postgresql", "sqlite"}:
            raise ServiceError("Unsupported usage database", "usage_storage")
        insert = postgresql_insert if dialect == "postgresql" else sqlite_insert
        session.execute(insert(table).values(
            service="gemini_search_ledger_lock", day=date(1970, 1, 1),
            count=0, updated_at=now,
        ).on_conflict_do_update(
            index_elements=[table.c.service, table.c.day], set_={"updated_at": now},
        ))

    def _unit_expressions(self):
        event = GeminiUsageEvent
        active = ((event.source == "api") & event.search_enabled
                  & (event.search_units > 0))
        queries = func.coalesce(event.search_queries, 0)
        billed = case((event.source == "billing_baseline", queries), else_=0)
        observed = case((active, queries), else_=0)
        estimated = case((
            active & ((event.status != "success") | event.search_queries.is_(None))
            & (queries < self.reservation), self.reservation - queries,
        ), else_=0)
        return billed, observed, estimated

    def _used(self, session, now):
        billed, observed, estimated = self._unit_expressions()
        return session.scalar(select(func.coalesce(func.sum(billed + observed + estimated), 0)).where(
            GeminiUsageEvent.started_at > now - timedelta(days=30),
        ))

    def _storage_error(self, exc):
        raise ServiceError(
            "Gemini usage ledger unavailable", "usage_storage",
            component=type(self).__name__,
            cause="Rejestr zuzycia niedostepny; kolejne zapytania sa blokowane",
        ) from exc

    def reserve(self, model, search_enabled, purpose=None):
        now = self._now()
        event_id = uuid.uuid4().hex
        units = self.reservation if search_enabled else 0
        purpose = _validate_purpose(
            _search_purpose.get() if purpose is None else purpose,
        )
        try:
            with self._factory()() as session, session.begin():
                self._lock(session, now)
                if search_enabled and self._used(session, now) + units > self.limit:
                    raise ServiceError(
                        "Rolling 30-day Search budget exhausted", "search_budget",
                        component=type(self).__name__,
                        cause="Brak rezerwy w limicie Search 30 dni; zapytanie nie zostalo wyslane",
                    )
                session.add(GeminiUsageEvent(
                    id=event_id, started_at=now, model=model,
                    request_id=request_id.get(), purpose=purpose,
                    http_sent=False, source="api", status="pending",
                    search_enabled=search_enabled, search_units=units,
                ))
        except SQLAlchemyError as exc:
            self._storage_error(exc)
        return event_id

    def complete(self, event_id, *, sent, status, http_status, error_kind,
                 latency_ms, usage, grounding, model_version=None):
        now = self._now()
        try:
            with self._factory()() as session, session.begin():
                self._lock(session, now)
                event = session.get(GeminiUsageEvent, event_id)
                if event is None or event.status != "pending":
                    raise ServiceError("Usage reservation is missing or already completed", "usage_storage")
                event.completed_at = now
                event.status, event.http_status = status, http_status
                event.http_sent = bool(sent)
                event.error_kind, event.latency_ms = error_kind, max(0, int(latency_ms))
                event.model_version = model_version if isinstance(model_version, str) else None
                for field in ("input", "output", "thinking", "total", "cached"):
                    setattr(event, f"{field}_tokens", usage.get(field))
                event.search_queries = grounding.get("queries")
                if not sent:
                    event.search_units = 0
                elif event.search_enabled and event.search_queries is not None:
                    measured_units = event.search_queries
                    event.search_units = (
                        measured_units if status == "success"
                        else max(event.search_units, measured_units)
                    )
        except SQLAlchemyError as exc:
            self._storage_error(exc)

    def snapshot(self):
        now = self._now()
        billed, observed, estimated = self._unit_expressions()
        try:
            with self._factory()() as session:
                billed_units, queries, estimated_units = session.execute(select(*(
                    func.coalesce(func.sum(expression), 0)
                    for expression in (billed, observed, estimated)
                )).where(
                    GeminiUsageEvent.started_at > now - timedelta(days=30),
                )).one()
                used = billed_units + queries + estimated_units
                return {
                    "window_start": (now - timedelta(days=30)).isoformat() + "Z",
                    "window_end": now.isoformat() + "Z", "limit": self.limit,
                    "used": used, "remaining": max(0, self.limit - used),
                    "reservation": self.reservation, "observed_queries": queries,
                    "billed_units": billed_units, "estimated_units": estimated_units,
                }
        except SQLAlchemyError as exc:
            self._storage_error(exc)

    def quota_summary(self):
        now = self._now()
        event = GeminiUsageEvent
        conditions = {
            "responses": event.status == "success",
            "http_attempts": event.http_sent.is_(True),
            "http_failed": event.http_sent.is_(True) & (event.status == "error"),
            "search_unconfirmed": (event.status == "success") & event.search_enabled
            & (func.coalesce(event.search_queries, 0) == 0),
            "unknown_http_attempts": event.http_sent.is_(None),
        }
        try:
            with self._factory()() as session:
                row = session.execute(select(*(
                    func.coalesce(func.sum(case((condition, 1), else_=0)), 0).label(name)
                    for name, condition in conditions.items()
                )).where(
                    event.source == "api",
                    event.started_at > now - timedelta(days=30),
                )).mappings().one()
                return dict(row)
        except SQLAlchemyError as exc:
            self._storage_error(exc)

    def usage_by_purpose(self, days=30):
        if not 1 <= days <= 3650:
            raise ValueError("days must be between 1 and 3650")
        now = self._now()
        event = GeminiUsageEvent
        _, observed, estimated = self._unit_expressions()
        http_attempts = func.coalesce(func.sum(case(
            (event.http_sent.is_(True), 1), else_=0,
        )), 0)
        unknown_http_attempts = func.coalesce(func.sum(case(
            (event.http_sent.is_(None), 1), else_=0,
        )), 0)
        try:
            with self._factory()() as session:
                rows = session.execute(select(
                    event.purpose,
                    func.count().label("events"),
                    http_attempts.label("http_attempts"),
                    unknown_http_attempts.label("unknown_http_attempts"),
                    func.coalesce(func.sum(observed), 0).label("observed_queries"),
                    func.coalesce(func.sum(estimated), 0).label("estimated_units"),
                ).where(
                    event.source == "api",
                    event.started_at > now - timedelta(days=days),
                ).group_by(event.purpose).order_by(event.purpose)).mappings()
                return [dict(row) for row in rows]
        except SQLAlchemyError as exc:
            self._storage_error(exc)

    def daily_report(self, days=30):
        if not 1 <= days <= 3650:
            raise ValueError("days must be between 1 and 3650")
        now = self._now()
        event = GeminiUsageEvent
        columns = [func.date(event.started_at).label("date"), event.model, event.source,
                   event.purpose, event.status, func.count().label("events")]
        columns.append(func.coalesce(func.sum(case(
            (event.http_sent.is_(True), 1), else_=0,
        )), 0).label("http_attempts"))
        columns.append(func.coalesce(func.sum(case(
            (event.http_sent.is_(None), 1), else_=0,
        )), 0).label("unknown_http_attempts"))
        columns.extend(func.sum(getattr(event, field)).label(field) for field in (
            "input_tokens", "output_tokens", "thinking_tokens", "total_tokens",
            "cached_tokens", "search_queries",
        ))
        billed, observed, estimated = self._unit_expressions()
        columns.extend([
            func.sum(billed + observed + estimated).label("search_units"),
            func.sum(billed).label("billed_units"),
            func.sum(observed).label("observed_queries"),
            func.sum(estimated).label("estimated_units"),
        ])
        columns.extend(func.count(getattr(event, field)).label(field + "_known_events") for field in (
            "input_tokens", "output_tokens", "thinking_tokens", "total_tokens", "search_queries",
        ))
        try:
            with self._factory()() as session:
                rows = session.execute(select(*columns).where(
                    event.started_at > now - timedelta(days=days),
                ).group_by(
                    func.date(event.started_at), event.model, event.source,
                    event.purpose, event.status,
                )
                    .order_by(
                        func.date(event.started_at), event.model, event.purpose, event.status,
                    )).mappings()
                return [dict(row) for row in rows]
        except SQLAlchemyError as exc:
            self._storage_error(exc)

    def import_search_baseline(self, key, units, observed_at):
        if not isinstance(units, int) or isinstance(units, bool) or units < 0:
            raise ValueError("Baseline units must be a non-negative integer")
        now = self._now()
        if observed_at.utcoffset() is None:
            raise ValueError("Baseline observation must include a timezone")
        observed_at = observed_at.astimezone(timezone.utc).replace(tzinfo=None)
        if observed_at > now:
            raise ValueError("Baseline observation cannot be in the future")
        event_id = "baseline-" + key
        if len(event_id) > 64:
            raise ValueError("Baseline key is too long")
        try:
            with self._factory()() as session, session.begin():
                self._lock(session, now)
                existing = session.get(GeminiUsageEvent, event_id)
                if existing is not None:
                    if existing.search_queries != units or existing.started_at != observed_at:
                        raise ValueError("Baseline key already exists with different values")
                    return False
                session.add(GeminiUsageEvent(
                    id=event_id, started_at=observed_at, completed_at=now,
                    model="gemini-3-family", source="billing_baseline", status="imported",
                    purpose="billing_baseline", http_sent=None,
                    search_enabled=True, search_queries=units,
                    search_units=units,
                ))
        except SQLAlchemyError as exc:
            self._storage_error(exc)
        return True