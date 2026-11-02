import json
import logging
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler

import httpx
import pytest

from services.error_handling import (
    ErrorRateMonitor, RetryPolicy, call_with_retry, check_services, classify,
    format_error_notification,
)
from services.llm import GeminiWebSearchEngine, OllamaLLMService
from services.llm.base import (
    AuthenticationError, InvalidInputError, OutOfMemoryError, ServiceConnectionError,
    ServiceError, ServiceTimeoutError, service_error,
)
from services.logging_config import get_logger, setup_logging
from telegram_bot import handle_message
from test_llm_services import Browser, Element, browser_clock  # noqa: F401
from test_telegram_bot import FakeBackend, FakeTelegram, telegram_message


@pytest.mark.parametrize("kind,typed,builtin", [
    ("timeout", ServiceTimeoutError, TimeoutError),
    ("auth", AuthenticationError, ServiceError),
    ("connection", ServiceConnectionError, ConnectionError),
    ("oom", OutOfMemoryError, MemoryError),
    ("input", InvalidInputError, ValueError),
])
def test_typed_errors_keep_kind_and_builtin_base(kind, typed, builtin):
    error = service_error("boom", kind, component="X", cause="why")
    assert type(error) is typed and isinstance(error, builtin)
    assert (error.kind, error.component, error.cause) == (kind, "X", "why")
    assert type(service_error("boom", "http")) is ServiceError


@pytest.mark.parametrize("error,category,headline", [
    (ServiceTimeoutError("slow"), "timeout", "⏱️"),
    (AuthenticationError("login"), "auth", "🔐"),
    (ServiceConnectionError("down"), "connection", "📡"),
    (OutOfMemoryError("ram"), "oom", "💾"),
    (ValueError("bad"), "input", "⚠️"),
    (RuntimeError("bug"), "unexpected", "🚨"),
    (TimeoutError("builtin"), "timeout", "⏱️"),
])
def test_each_error_type_has_its_own_actionable_message(error, category, headline):
    assert classify(error) == category
    text = format_error_notification(
        error, "GeminiWebSearchEngine", "Why?", datetime(2026, 10, 12, 14, 23, 45, tzinfo=timezone.utc)
    )
    assert text.startswith(headline)
    assert "Komponent: GeminiWebSearchEngine" in text
    assert "2026-10-12 16:23:45 CEST" in text
    assert "/ask Why?" in text and "bot_errors.log" in text


def test_retry_only_transient_errors_with_exponential_backoff():
    sleeps, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ServiceTimeoutError("slow")
        return "ok"

    assert call_with_retry(flaky, RetryPolicy(3, 5), sleep=sleeps.append) == "ok"
    assert sleeps == [5, 10]

    calls.clear()
    with pytest.raises(ServiceTimeoutError):
        call_with_retry(flaky, RetryPolicy(2, 5), sleep=sleeps.append)
    assert len(calls) == 2

    def denied():
        calls.append(1)
        raise AuthenticationError("login")

    calls.clear()
    with pytest.raises(AuthenticationError):
        call_with_retry(denied, RetryPolicy(5, 0), sleep=sleeps.append)
    assert len(calls) == 1


@pytest.mark.parametrize("name,value", [
    ("RETRY_MAX_ATTEMPTS", "0"), ("RETRY_MAX_ATTEMPTS", "x"),
    ("RETRY_BACKOFF_SECONDS", "-1"), ("RETRY_BACKOFF_SECONDS", "nan"),
    ("ERROR_ALERT_THRESHOLD", "0"),
])
def test_error_settings_are_validated(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        RetryPolicy.from_env() if name.startswith("RETRY") else ErrorRateMonitor.from_env()


def test_error_rate_monitor_alerts_once_per_hour_above_threshold():
    now = [0.0]
    monitor = ErrorRateMonitor(threshold=3, clock=lambda: now[0])
    assert [monitor.record("Gemini", "TimeoutError", "x") for _ in range(5)] == [
        False, False, False, True, False,
    ]
    now[0] = 3600
    assert monitor.count() == 0
    assert "Ostatnie błędy" in monitor.status_text()


def test_ask_failures_notify_user_and_alert_admin_after_threshold(monkeypatch):
    monkeypatch.setenv("RETRY_BACKOFF_SECONDS", "0")

    class Search:
        def ask(self, question):
            raise AuthenticationError("Browser login required", component="GeminiWebSearchEngine")

    telegram, monitor = FakeTelegram(), ErrorRateMonitor(threshold=3)
    for _ in range(4):
        handle_message(telegram_message("/ask Question"), 42, FakeBackend(), telegram,
                       web_search=Search(), monitor=monitor)
    errors = [text for chat, text in telegram.messages if chat == 100]
    assert len(errors) == 4
    assert all(text.startswith("🔐") and "GeminiWebSearchEngine" in text for text in errors)
    alerts = [text for chat, text in telegram.messages if chat == 42]
    assert len(alerts) == 1 and "Alert admina" in alerts[0]

    handle_message(telegram_message("/status"), 42, FakeBackend(), telegram, monitor=monitor)
    assert "Błędy w ostatniej godzinie: 4" in telegram.messages[-1][1]


def test_unexpected_error_is_reported_instead_of_crashing():
    class Search:
        def ask(self, question):
            raise KeyError("boom")

    telegram = FakeTelegram()
    handle_message(telegram_message("/ask Question"), 42, FakeBackend(), telegram,
                   web_search=Search())
    assert len(telegram.messages) == 1
    assert telegram.messages[0][1].startswith("🚨") and "KeyError" in telegram.messages[0][1]


def test_gemini_timeout_reports_popup_and_closes_browser(browser_clock):
    class PopupBrowser(Browser):
        def find_elements(self, by, selector):
            if selector == GeminiWebSearchEngine.popup_selector:
                return [Element()]
            return super().find_elements(by, selector)

    browser = PopupBrowser("timeout")
    with pytest.raises(TimeoutError) as caught:
        GeminiWebSearchEngine(driver_factory=lambda: browser).ask("Question")
    assert caught.value.component == "GeminiWebSearchEngine"
    assert "popup" in caught.value.cause
    assert browser.closed


def test_gemini_empty_question_is_invalid_input():
    with pytest.raises(ValueError):
        GeminiWebSearchEngine(driver_factory=lambda: pytest.fail("no browser")).ask("  ")


def test_ollama_preflight_invalid_model_and_health_check():
    def offline(request):
        raise httpx.ConnectError("refused")

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        service = OllamaLLMService(client=client)
        with pytest.raises(ConnectionError) as caught:
            service.format_response("Source", "Instructions")
        assert caught.value.component == "OllamaLLMService"
        assert service.health_check()["status"] == "error"

    def missing_model(request):
        if request.method == "GET":
            return httpx.Response(200, json={"models": []})
        return httpx.Response(404, json={"error": "model 'llama3.1:8b' not found"})

    with httpx.Client(transport=httpx.MockTransport(missing_model)) as client:
        service = OllamaLLMService(client=client)
        with pytest.raises(ServiceError) as caught:
            service.format_response("Source", "Instructions")
        assert caught.value.kind == "model" and "llama3.1:8b" in caught.value.cause
        assert service.health_check()["status"] == "ok"


def test_errors_are_written_to_daily_rotated_json_log(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    names = ["eclipsis.ai", "eclipsis.ai.llm", "eclipsis.ai.web_search", "eclipsis.ai.bot",
             "eclipsis.ai.routing"]
    previous = [(logging.getLogger(name), logging.getLogger(name).handlers[:],
                 logging.getLogger(name).level, logging.getLogger(name).propagate) for name in names]
    try:
        setup_logging()
        handler = next(h for h in logging.getLogger("eclipsis.ai").handlers
                       if isinstance(h, TimedRotatingFileHandler))
        assert handler.when == "MIDNIGHT" and handler.backupCount == 5
        get_logger("bot").info("not an error")
        try:
            raise ServiceTimeoutError("Timeout after 30s")
        except ServiceTimeoutError as exc:
            get_logger("bot").error("Search failed", exc_info=exc, extra={
                "component": "GeminiWebSearchEngine", "user_id": 12345,
                "question": "Why did PKO.BP fall?", "error_type": "TimeoutError",
                "cause": "Possible popup", "action_taken": "sent_telegram_notification",
            })
        check_services({"llm": type("Down", (), {"health_check": lambda self: {
            "status": "error", "error": "ConnectError"}})()})
        lines = [json.loads(line) for line in
                 (tmp_path / "bot_errors.log").read_text().splitlines()]
        assert len(lines) == 2
        entry = lines[0]
        assert entry["timestamp"].endswith("Z") and entry["level"] == "ERROR"
        assert entry["component"] == "GeminiWebSearchEngine"
        assert entry["user_id"] == 12345 and entry["question"] == "Why did PKO.BP fall?"
        assert entry["error_type"] == "TimeoutError"
        assert entry["error_message"] == "Timeout after 30s"
        assert entry["cause"] == "Possible popup"
        assert "Traceback" in entry["traceback"]
        assert entry["action_taken"] == "sent_telegram_notification"
        assert lines[1]["component"] == "llm" and lines[1]["error_type"] == "HealthCheckFailed"
    finally:
        for logger, handlers, level, propagate in previous:
            for handler in logger.handlers:
                if handler not in handlers:
                    handler.close()
            logger.handlers = handlers
            logger.setLevel(level)
            logger.propagate = propagate
