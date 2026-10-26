"""Daily price refresh job (APScheduler), run at 18:00 UTC.

The job's summary and errors are always recorded in the ``logs`` table: via
the application's ``DatabaseLogHandler`` when it is active (production), or
written directly otherwise.
"""

import logging
import os
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from logging_config import APP_LOGGER_NAME, DatabaseLogHandler, get_logger, redact
from instrument_logging import catalog_label, single_line
from prices.providers import ProviderConfigurationError, TwelveDataProvider
from prices.router import PriceProviderRouter
from prices.service import (
    RefreshInProgressError,
    RefreshSummary,
    get_base_currency,
    get_price_provider,
    latest_price,
    refresh_prices,
    tracked_symbols,
)


JOB_ID = "daily_price_refresh"
JOB_USER_ACTION = "prices.scheduled_refresh"
JOB_ENDPOINT = f"SCHEDULER {JOB_ID}"
REFRESH_HOUR_UTC = 18
REFRESH_MINUTE_UTC = 0

logger = get_logger("prices.scheduler")


def _default_session_factory() -> Any:
    from models import SessionLocal

    return SessionLocal()


def _db_handler_will_record(level: int) -> bool:
    app_logger = logging.getLogger(APP_LOGGER_NAME)
    return logger.isEnabledFor(level) and any(
        isinstance(handler, DatabaseLogHandler) for handler in app_logger.handlers
    )


def _log_job(
    level: int,
    message: str,
    session_factory: Callable[[], Any],
    exc_info: bool = False,
) -> None:
    extra = {"user_action": JOB_USER_ACTION, "endpoint": JOB_ENDPOINT}
    logger.log(level, message, extra=extra, exc_info=exc_info)
    if _db_handler_will_record(level):
        return

    from models import Log

    session = None
    try:
        session = session_factory()
        session.add(
            Log(
                level=logging.getLevelName(level),
                logger_name=logger.name,
                message=redact(message),
                exception=redact(traceback.format_exc()) if exc_info else None,
                user_action=JOB_USER_ACTION,
                endpoint=JOB_ENDPOINT,
                timestamp=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        session.commit()
    except Exception:
        if session is not None:
            session.rollback()
        logger.exception("Could not record the price refresh job log")
    finally:
        if session is not None:
            session.close()


def run_scheduled_refresh(
    session_factory: Callable[[], Any] = _default_session_factory,
    provider_factory: Callable[[], TwelveDataProvider | PriceProviderRouter | None] = get_price_provider,
) -> RefreshSummary | None:
    """Job body; never raises so the scheduler keeps running."""
    session = None
    try:
        provider = provider_factory()
        if provider is None:
            _log_job(
                logging.WARNING,
                "Scheduled price refresh skipped: no providers enabled; TWELVE_DATA_API_KEY is not set",
                session_factory,
            )
            return None
        session = session_factory()
        summary = refresh_prices(session, provider, get_base_currency())
        failed = ", ".join(
            f"{catalog_label(session, failure.symbol)} ({single_line(failure.reason)})"
            for failure in summary.failed
        )
    except RefreshInProgressError:
        _log_job(
            logging.WARNING,
            "Scheduled price refresh skipped: another refresh is running",
            session_factory,
        )
        return None
    except ProviderConfigurationError as exc:
        _log_job(
            logging.ERROR,
            f"Scheduled price refresh failed: {exc}",
            session_factory,
        )
        return None
    except Exception:
        _log_job(
            logging.ERROR,
            "Scheduled price refresh failed with an unexpected error",
            session_factory,
            exc_info=True,
        )
        return None
    finally:
        if session is not None:
            session.close()

    message = (
        f"Scheduled price refresh finished: requested={len(summary.requested)} "
        f"refreshed={len(summary.refreshed)} failed={len(summary.failed)}"
    )
    if failed:
        message = f"{message}; failures: {failed}"
    _log_job(
        logging.WARNING if summary.failed else logging.INFO,
        message,
        session_factory,
    )
    return summary


def run_startup_refresh(
    session_factory: Callable[[], Any] = _default_session_factory,
    provider_factory: Callable[[], Any] = get_price_provider,
    now: datetime | None = None,
) -> RefreshSummary | None:
    """Recover a missed daily run without blocking application startup."""
    now = now or datetime.now(timezone.utc)
    cutoff = now.astimezone(timezone.utc).replace(
        hour=REFRESH_HOUR_UTC, minute=REFRESH_MINUTE_UTC, second=0, microsecond=0,
    )
    if cutoff > now:
        cutoff -= timedelta(days=1)
    session = None
    try:
        session = session_factory()
        stale = False
        for symbol in tracked_symbols(session):
            latest = latest_price(session, symbol)
            if (
                latest is None
                or latest.fetched_at < cutoff.replace(tzinfo=None)
                or latest.timestamp.date() < now.date() - timedelta(days=7)
            ):
                stale = True
                break
    except Exception:
        _log_job(logging.ERROR, "Startup price freshness check failed", session_factory, exc_info=True)
        return None
    finally:
        if session is not None:
            session.close()
    if stale:
        _log_job(logging.INFO, "Startup price refresh: missed run or stale data detected", session_factory)
        return run_scheduled_refresh(session_factory, provider_factory)
    return None


def scheduler_enabled() -> bool:
    value = os.getenv("PRICE_SCHEDULER_ENABLED", "true").strip().lower()
    return value not in {"0", "false", "no", "off"}


def create_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=timezone.utc)
    scheduler.add_job(
        run_scheduled_refresh,
        CronTrigger(
            hour=REFRESH_HOUR_UTC, minute=REFRESH_MINUTE_UTC, timezone=timezone.utc
        ),
        id=JOB_ID,
        name="Daily price refresh (multi-provider)",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    return scheduler


def start_scheduler() -> BackgroundScheduler | None:
    """Start the daily job and recover missed runs if any provider is enabled."""
    if not scheduler_enabled():
        logger.info("Price scheduler disabled (PRICE_SCHEDULER_ENABLED=false)")
        return None
    if get_price_provider() is None:
        logger.warning("Price scheduler not started: no price providers enabled")
        return None
    scheduler = create_scheduler()
    if os.getenv("PRICE_STARTUP_REFRESH_ENABLED", "true").strip().lower() not in {"0", "false", "no", "off"}:
        scheduler.add_job(run_startup_refresh, id="startup_price_refresh")
    scheduler.start()
    logger.info(
        "Price scheduler started: daily at %02d:%02d UTC, next run %s",
        REFRESH_HOUR_UTC,
        REFRESH_MINUTE_UTC,
        scheduler.get_job(JOB_ID).next_run_time,
    )
    return scheduler
