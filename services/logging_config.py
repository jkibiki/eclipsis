"""Rotating, redacted component logs without changing the API's logging setup."""

import json
import logging
import os
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from logging_config import redact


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


def get_logger(component: str) -> logging.Logger:
    return logging.getLogger(f"eclipsis.ai.{component}")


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
    for component in ("llm", "web_search", "bot"):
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
    # Telegram URLs and browser wire traces can contain credentials.
    for name in ("httpx", "httpcore", "selenium", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)
