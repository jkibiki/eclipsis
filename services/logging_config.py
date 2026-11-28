"""Rotating, redacted component logs without changing the API's logging setup."""

import json
import logging
import os
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from pathlib import Path
from uuid import uuid4

from logging_config import DatabaseLogHandler, PRODUCTION_ENVIRONMENTS, _env_bool, redact


request_id: ContextVar[str | None] = ContextVar("ai_request_id", default=None)
_SECRET_KEY = re.compile(
    r"password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|authorization|credential", re.I
)


def _redact(value):
    if isinstance(value, dict):
        return {
            key: "***" if _SECRET_KEY.search(str(key)) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        value = redact(value)
        value = re.sub(r"(api\.telegram\.org/bot)[^/\s]+", r"\1***", value)
        for key, secret in os.environ.items():
            if _SECRET_KEY.search(key) and secret:
                value = value.replace(secret, "***")
    return value


class ComponentFormatter(logging.Formatter):
    def __init__(self, json_format: bool = True) -> None:
        super().__init__()
        self.json_format = json_format

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "component": record.name.rsplit(".", 1)[-1],
            "action": getattr(record, "action", "message"),
            "request_id": getattr(record, "request_id", request_id.get()),
            "latency_ms": getattr(record, "latency_ms", None),
            "message": record.getMessage(),
            "context": getattr(record, "context", {}),
            "error": self.formatException(record.exc_info) if record.exc_info else None,
        }
        data = _redact(data)
        if self.json_format:
            return json.dumps(data, ensure_ascii=False, default=str)
        return " ".join(f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
                        for key, value in data.items())


class ErrorFormatter(logging.Formatter):
    """One flat JSON object per error for ``bot_errors.log``."""

    def format(self, record: logging.LogRecord) -> str:
        exc = record.exc_info[1] if record.exc_info else None
        data = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "component": getattr(record, "component", None) or record.name.rsplit(".", 1)[-1],
            "request_id": getattr(record, "request_id", request_id.get()),
            "user_id": getattr(record, "user_id", None),
            "question": getattr(record, "question", None),
            "error_type": getattr(record, "error_type", None) or (
                type(exc).__name__ if exc else None),
            "error_message": getattr(record, "error_message", None) or (
                str(exc) if exc else record.getMessage()),
            "cause": getattr(record, "cause", None),
            "message": record.getMessage(),
            "context": getattr(record, "context", {}),
            "traceback": self.formatException(record.exc_info) if record.exc_info else None,
            "action_taken": getattr(record, "action_taken", None),
        }
        return json.dumps(_redact(data), ensure_ascii=False, default=str)


def get_logger(component: str) -> logging.Logger:
    return logging.getLogger(f"eclipsis.ai.{component}")


def log_routing_event(query: str, engine: str, outcome: str, *, routing_id=None, **details):
    identifier = routing_id or request_id.get() or uuid4().hex
    data = _redact({
        "request_id": identifier, "query": query[:1000],
        "query_truncated": len(query) > 1000,
        "engine": engine, "outcome": outcome, **details,
    })
    expected_unsupported_intent = (
        outcome == "failed"
        and details.get("stage") == "primary"
        and details.get("error_kind") == "unsupported_intent"
    )
    get_logger("routing").log(
        logging.WARNING if outcome == "failed" and not expected_unsupported_intent else logging.INFO,
        json.dumps(data, ensure_ascii=False),
        extra={"action": "nl_routing", "user_action": "telegram.nl_routing",
               "request_id": identifier, "context": data},
    )


def setup_logging() -> None:
    """Idempotently configure only the AI/bot logger tree."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("Invalid LOG_LEVEL")
    log_format = os.getenv("LOG_FORMAT", "json").lower()
    if log_format not in {"json", "text"}:
        raise ValueError("LOG_FORMAT must be json or text")
    directory = Path(os.getenv("LOG_DIR", "./logs"))
    directory.mkdir(parents=True, exist_ok=True)
    parent = logging.getLogger("eclipsis.ai")
    parent.setLevel(level)
    parent.propagate = False
    for handler in parent.handlers[:]:
        parent.removeHandler(handler)
        handler.close()
    console = logging.StreamHandler()
    console.setFormatter(ComponentFormatter(log_format == "json"))
    parent.addHandler(console)
    # Every ERROR from any AI/bot component, rotated daily, 5 days kept.
    errors = TimedRotatingFileHandler(
        directory / "bot_errors.log", when="midnight", backupCount=5,
        encoding="utf-8", utc=True,
    )
    errors.setLevel(logging.ERROR)
    errors.setFormatter(ErrorFormatter())
    parent.addHandler(errors)
    for component in ("llm", "web_search", "bot", "routing"):
        logger = get_logger(component)
        logger.setLevel(level)
        logger.propagate = True
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()
        handler = RotatingFileHandler(
            directory / f"{component}.log", maxBytes=5_000_000,
            backupCount=3, encoding="utf-8",
        )
        handler.setFormatter(ComponentFormatter(log_format == "json"))
        logger.addHandler(handler)
        if component == "routing" and _env_bool(
            "LOG_TO_DB", os.getenv("ENVIRONMENT", "development").strip().lower()
            in PRODUCTION_ENVIRONMENTS,
        ):
            logger.addHandler(DatabaseLogHandler())
    # Telegram URLs and browser wire traces can contain credentials.
    for name in ("httpx", "httpcore", "selenium", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)
