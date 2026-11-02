"""Application logging: environment-aware handlers, PostgreSQL storage and
redaction of sensitive values.

Environment variables (all optional, read from the process or `.env`):

- ``ENVIRONMENT``: ``development`` (default) or ``production``.
  Development logs to stdout at DEBUG; production logs to the ``logs`` table
  and to a rotating file at INFO.
- ``LOG_LEVEL``: overrides the level (DEBUG, INFO, WARNING, ERROR, CRITICAL).
- ``LOG_TO_DB``, ``LOG_TO_CONSOLE``: ``true``/``false`` overrides.
- ``LOG_FILE``: overrides the file path; an empty value disables file logging.
"""

import json
import logging
import logging.handlers
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


APP_LOGGER_NAME = "eclipsis"
DEFAULT_LOG_FILE = "logs/eclipsis.log"
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s [%(endpoint)s] %(message)s"
PRODUCTION_ENVIRONMENTS = {"production", "prod", "docker"}

# "METHOD /path" of the HTTP request being processed; set by
# RequestContextMiddleware and attached to every log record.
current_endpoint: ContextVar[str | None] = ContextVar(
    "eclipsis_current_endpoint", default=None
)


def get_logger(name: str) -> logging.Logger:
    """Return a logger below the application logger (``eclipsis.<name>``)."""
    return logging.getLogger(f"{APP_LOGGER_NAME}.{name}")


# ============================================================================
# Redaction of sensitive data
# ============================================================================

REDACTED = "***"
_SENSITIVE_KEY = (
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key"
    r"|authorization|credentials?)"
)
_REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Credentials embedded in URLs, e.g. database connection strings.
    (
        re.compile(r"(?P<prefix>\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@]+:)[^\s@]+@"),
        rf"\g<prefix>{REDACTED}@",
    ),
    # Authorization header values (bearer scheme).
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer " + REDACTED),
    # key=value / key: value pairs whose key looks sensitive.
    (
        re.compile(
            r"(?i)(?P<key>\b[\w-]*" + _SENSITIVE_KEY + r"[\w-]*[\"']?\s*[:=]\s*)"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,;&}\]]+)"
        ),
        rf"\g<key>{REDACTED}",
    ),
]


def redact(text: str) -> str:
    """Mask passwords, tokens and credentials embedded in ``text``."""
    if text.lstrip().startswith(("{", "[")):
        try:
            value = json.loads(text)
            return json.dumps(_redact_json(value), ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
    for pattern, replacement in _REDACTION_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _redact_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: REDACTED if re.search(_SENSITIVE_KEY, key, re.IGNORECASE)
            else _redact_json(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    if isinstance(value, str):
        return redact(value)
    return value


class SensitiveDataFilter(logging.Filter):
    """Redacts the message and adds the ``endpoint``/``user_action`` fields."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        if getattr(record, "endpoint", None) is None:
            record.endpoint = current_endpoint.get()
        if not hasattr(record, "user_action"):
            record.user_action = None
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that also redacts tracebacks and stack traces."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))

    def formatException(self, ei: Any) -> str:  # noqa: N802 (logging API)
        return redact(super().formatException(ei))

    def formatStack(self, stack_info: str) -> str:  # noqa: N802 (logging API)
        return redact(super().formatStack(stack_info))


# ============================================================================
# PostgreSQL handler
# ============================================================================

_STOP = object()


def _truncate(value: object, length: int) -> str | None:
    if value is None:
        return None
    return str(value)[:length]


class DatabaseLogHandler(logging.Handler):
    """Writes log records to the ``logs`` table without blocking the caller.

    ``emit`` only converts the record and puts it on an in-memory queue; a
    background thread inserts queued entries in batches using its own
    session. When the queue is full new records are dropped (and counted in
    ``dropped``) instead of slowing down API requests. Database errors are
    reported on stderr and never raised to the caller.
    """

    def __init__(
        self,
        session_factory: Callable[[], Any] | None = None,
        level: int = logging.NOTSET,
        max_queue_size: int = 10_000,
        batch_size: int = 100,
    ) -> None:
        super().__init__(level)
        self._session_factory = session_factory
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=max_queue_size)
        self._batch_size = batch_size
        self._exception_formatter = RedactingFormatter()
        self.dropped = 0
        self._reported_dropped = 0
        self.addFilter(SensitiveDataFilter())
        self._worker = threading.Thread(
            target=self._run, name="eclipsis-db-log-writer", daemon=True
        )
        self._worker.start()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._queue.put_nowait(self._to_entry(record))
        except queue.Full:
            self.dropped += 1
        except Exception:
            self.handleError(record)

    def _to_entry(self, record: logging.LogRecord) -> dict[str, Any]:
        # Tracebacks must be formatted here: exc_info is not safe to keep.
        exception = None
        if record.exc_info:
            exception = self._exception_formatter.formatException(record.exc_info)
        elif record.exc_text:
            exception = redact(record.exc_text)
        if record.stack_info:
            stack = self._exception_formatter.formatStack(record.stack_info)
            exception = f"{exception}\n{stack}" if exception else stack
        return {
            "level": record.levelname[:20],
            "logger_name": record.name[:100],
            "message": redact(record.getMessage()),
            "exception": exception,
            "user_action": _truncate(getattr(record, "user_action", None), 255),
            "endpoint": _truncate(getattr(record, "endpoint", None), 255),
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).replace(
                tzinfo=None
            ),
        }

    def _run(self) -> None:
        stop = False
        while not stop:
            batch = []
            item = self._queue.get()
            processed = 1
            if item is _STOP:
                stop = True
            else:
                batch.append(item)
            while not stop and len(batch) < self._batch_size:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                processed += 1
                if item is _STOP:
                    stop = True
                else:
                    batch.append(item)
            try:
                if batch:
                    self._write(batch)
            except Exception as exc:  # never let logging crash the API
                print(
                    f"eclipsis: failed to write {len(batch)} log entries "
                    f"to the database: {redact(repr(exc))}",
                    file=sys.stderr,
                )
            finally:
                self._report_dropped()
                for _ in range(processed):
                    self._queue.task_done()

    def _report_dropped(self) -> None:
        dropped = self.dropped
        if dropped != self._reported_dropped:
            print(
                f"eclipsis: log queue full, dropped "
                f"{dropped - self._reported_dropped} log entries",
                file=sys.stderr,
            )
            self._reported_dropped = dropped

    def _write(self, batch: list[dict[str, Any]]) -> None:
        # Imported lazily so that importing this module does not create
        # the application engine.
        from models import Log, SessionLocal

        session_factory = self._session_factory or SessionLocal
        session = session_factory()
        try:
            session.add_all([Log(**entry) for entry in batch])
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def flush(self) -> None:
        """Block until every queued record has been written (or failed)."""
        if self._worker.is_alive():
            self._queue.join()

    def close(self) -> None:
        if self._worker.is_alive():
            self._queue.put(_STOP)
            self._worker.join(timeout=10)
        super().close()


# ============================================================================
# Configuration
# ============================================================================

def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_level(name: str) -> int:
    level = logging.getLevelName(name.strip().upper())
    if not isinstance(level, int):
        raise ValueError(f"Invalid LOG_LEVEL: {name!r}")
    return level


def configure_logging(
    environment: str | None = None,
    level: str | None = None,
    log_to_db: bool | None = None,
    log_file: str | None = None,
    log_to_console: bool | None = None,
    session_factory: Callable[[], Any] | None = None,
) -> logging.Logger:
    """Configure the ``eclipsis`` logger. Safe to call more than once.

    Explicit arguments win over environment variables, which win over the
    defaults for the environment.
    """
    load_dotenv()
    environment = (
        environment or os.getenv("ENVIRONMENT") or "development"
    ).strip().lower()
    production = environment in PRODUCTION_ENVIRONMENTS

    level_name = level or os.getenv("LOG_LEVEL") or ("INFO" if production else "DEBUG")
    if log_to_db is None:
        log_to_db = _env_bool("LOG_TO_DB", production)
    if log_to_console is None:
        log_to_console = _env_bool("LOG_TO_CONSOLE", not production)
    if log_file is None:
        log_file = os.getenv("LOG_FILE", DEFAULT_LOG_FILE if production else "")

    logger = logging.getLogger(APP_LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(_parse_level(level_name))

    handlers: list[logging.Handler] = []
    if log_to_console:
        handlers.append(logging.StreamHandler(sys.stdout))
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file,
                maxBytes=5 * 1024 * 1024,
                backupCount=5,
                encoding="utf-8",
            )
        )
    if log_to_db:
        handlers.append(DatabaseLogHandler(session_factory=session_factory))

    formatter = RedactingFormatter(LOG_FORMAT)
    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(SensitiveDataFilter())
        logger.addHandler(handler)

    logger.debug(
        "Logging configured: environment=%s level=%s console=%s file=%s db=%s",
        environment,
        logging.getLevelName(logger.level),
        log_to_console,
        log_file or None,
        log_to_db,
    )
    return logger


# ============================================================================
# Request context middleware
# ============================================================================

request_logger = get_logger("request")


class RequestContextMiddleware:
    """ASGI middleware that records the current endpoint for log records,
    logs request completion at DEBUG and logs unhandled exceptions with the
    full traceback. Query strings are not logged."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        endpoint = f"{scope['method']} {scope['path']}"
        token = current_endpoint.set(endpoint)
        status_code = 500
        started = time.perf_counter()

        async def send_with_status(message: Any) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
            if status_code >= 500:
                request_logger.error(
                    "Server error response while processing %s: status=%s",
                    endpoint,
                    status_code,
                    extra={"user_action": "request.error"},
                )
        except Exception:
            request_logger.exception(
                "Unhandled error while processing %s",
                endpoint,
                extra={"user_action": "request.error"},
            )
            raise
        finally:
            request_logger.debug(
                "Request finished: status=%s duration_ms=%.1f",
                status_code,
                (time.perf_counter() - started) * 1000,
            )
            current_endpoint.reset(token)
