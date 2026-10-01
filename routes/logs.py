import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Security, status
from fastapi.security import APIKeyHeader
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models import Log, get_db
from schemas import LogLevel, LogListResponse, LogSummaryResponse

from logging_config import get_logger

logger = get_logger("routes.logs")

# Logs can contain tracebacks and internal details, so the endpoints require
# the X-API-Key header to match LOGS_API_KEY. Without a configured key the
# endpoints are disabled (fail closed).
api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="Value of LOGS_API_KEY",
)


def require_logs_api_key(api_key: str | None = Security(api_key_header)) -> None:
    expected = os.getenv("LOGS_API_KEY", "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Log endpoints are disabled: LOGS_API_KEY is not configured",
        )
    if api_key is None or not secrets.compare_digest(
        api_key.encode("utf-8"), expected.encode("utf-8")
    ):
        logger.warning(
            "Rejected log endpoint request: %s API key",
            "missing" if api_key is None else "invalid",
            extra={"user_action": "logs.auth"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "APIKey"},
        )


router = APIRouter(
    prefix="/logs",
    tags=["logs"],
    dependencies=[Depends(require_logs_api_key)],
)

ERROR_LEVELS = (LogLevel.ERROR.value, LogLevel.CRITICAL.value)


def _utcnow() -> datetime:
    # Log timestamps are stored as naive UTC datetimes.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _list(
    db: Session, levels: tuple[str, ...] | None, days: int, limit: int
) -> LogListResponse:
    query = select(Log).where(Log.timestamp >= _utcnow() - timedelta(days=days))
    if levels:
        query = query.where(Log.level.in_(levels))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = list(
        db.scalars(query.order_by(Log.timestamp.desc(), Log.id.desc()).limit(limit))
    )
    return LogListResponse(total=total or 0, items=items)


@router.get("", response_model=LogListResponse)
def list_logs(
    level: LogLevel | None = None,
    days: int = Query(default=7, ge=1, le=365),
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> LogListResponse:
    """Newest logs first; ``total`` counts all matches, ``items`` is limited."""
    levels = (level.value,) if level is not None else None
    return _list(db, levels, days, limit)


@router.get("/summary", response_model=LogSummaryResponse)
def logs_summary(db: Session = Depends(get_db)) -> LogSummaryResponse:
    """Number of log entries per level in the last 24 hours."""
    since = _utcnow() - timedelta(hours=24)
    counts = {level.value: 0 for level in LogLevel}
    rows = db.execute(
        select(Log.level, func.count())
        .where(Log.timestamp >= since)
        .group_by(Log.level)
    )
    for level, count in rows:
        counts[level] = count
    return LogSummaryResponse(since=since, total=sum(counts.values()), counts=counts)


@router.get("/errors", response_model=LogListResponse)
def recent_errors(
    days: int = Query(default=7, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> LogListResponse:
    """Recent ERROR and CRITICAL entries including their tracebacks."""
    return _list(db, ERROR_LEVELS, days, limit)
