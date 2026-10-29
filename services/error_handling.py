"""Error classification, Telegram error messages, retries and error-rate monitoring."""

import math
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from selenium.common.exceptions import TimeoutException as SeleniumTimeout
from selenium.common.exceptions import WebDriverException

from services.llm.base import ServiceError
from services.logging_config import _redact, get_logger
from services.time_display import as_warsaw


logger = get_logger("bot")
TRANSIENT = frozenset({"timeout", "connection", "overloaded"})
ERROR_LOG = "logs/bot_errors.log"

# category -> (canonical error type, Telegram headline, default cause)
CATEGORIES = {
    "timeout": (
        "TimeoutError",
        "⏱️ Przekroczono czas odpowiedzi usługi. Możliwy popup w Gemini albo wolna Ollama.",
        "Usługa nie odpowiedziała w limicie czasu",
    ),
    "auth": (
        "AuthenticationError",
        "🔐 Logowanie nieudane. Sprawdź login do Gemini na Pi — wygasłe cookies?",
        "Wymagane ponowne zalogowanie w profilu przeglądarki",
    ),
    "connection": (
        "ConnectionError",
        "📡 Utracono połączenie. Czy Ollama/Chromium działa na Pi?",
        "Usługa nieosiągalna",
    ),
    "oom": (
        "OutOfMemoryError",
        "💾 Brak pamięci na Pi. Zamknij inne aplikacje, zrestartuj Ollamę.",
        "Raspberry Pi zabrakło pamięci RAM",
    ),
    "input": (
        "ValueError",
        "⚠️ Nieprawidłowe dane wejściowe. Za długie pytanie? Spróbuj krótszego.",
        "Usługa odrzuciła dane wejściowe",
    ),
    "quota": (
        "RateLimitExceededError",
        "⏳ Przekroczono limit Gemini API. Spróbuj ponownie później.",
        "Limit zapytań lub quota Gemini API został przekroczony",
    ),
    "overloaded": (
        "ServiceUnavailableError",
        "🔥 Gemini API jest chwilowo przeciążone. Spróbuj ponownie za kilka minut.",
        "Model Gemini chwilowo niedostępny (HTTP 5xx)",
    ),
    "daily_limit": (
        "DailyLimitExceededError",
        "🛑 Osiągnięto dzienny limit zapytań do Gemini — pytanie nie zostało wysłane.",
        "Wykorzystano dzienny limit GEMINI_API_DAILY_LIMIT",
    ),
    "search_budget": (
        "SearchBudgetExceededError",
        "Brak rezerwy w lokalnym budzecie Search na 30 dni. Sprawdz /quota.",
        "Lokalny limit ochronny Search blokuje kolejne wyslanie",
    ),
    "usage_storage": (
        "UsageLedgerUnavailableError",
        "Rejestr zuzycia Gemini niedostepny. Wysylka zostala zablokowana.",
        "Sprawdz baze i /quota; nie ponawiaj zapytania automatycznie",
    ),
    "configuration": (
        None,
        "⚙️ Błąd konfiguracji usługi. Sprawdź silnik, model i adresy w .env.",
        "Nieprawidłowa konfiguracja lub brak modelu",
    ),
    "service": (
        None,
        "❗ Usługa zwróciła błąd lub nieprawidłową odpowiedź.",
        "Nieprawidłowa odpowiedź usługi",
    ),
    "unexpected": (
        None,
        "🚨 Nieoczekiwany błąd. Sprawdź /status lub zapytaj admina.",
        "Nieobsłużony wyjątek",
    ),
}


def classify(exc: BaseException) -> str:
    """Map any exception onto one of the CATEGORIES keys."""
    if isinstance(exc, ServiceError):
        if exc.kind in {"timeout", "auth", "connection", "oom", "input", "quota", "overloaded",
                        "daily_limit", "search_budget", "usage_storage"}:
            return exc.kind
        return "configuration" if exc.kind in {"configuration", "model"} else "service"
    if isinstance(exc, (TimeoutError, SeleniumTimeout, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, (ConnectionError, WebDriverException, httpx.TransportError)):
        return "connection"
    if isinstance(exc, MemoryError):
        return "oom"
    if isinstance(exc, ValueError):
        return "input"
    return "unexpected"


def error_type(exc: BaseException) -> str:
    return CATEGORIES[classify(exc)][0] or type(exc).__name__


def error_cause(exc: BaseException) -> str:
    return getattr(exc, "cause", None) or CATEGORIES[classify(exc)][2]


def _format_warsaw_clock(now: datetime, *, with_seconds: bool = False) -> str:
    local = as_warsaw(now)
    zone = local.tzname() or "CET"
    pattern = "%Y-%m-%d %H:%M:%S" if with_seconds else "%Y-%m-%d %H:%M"
    return f"{local.strftime(pattern)} {zone}"


def format_error_notification(
    exc: BaseException, component: str, question: str | None = None,
    now: datetime | None = None,
) -> str:
    """Actionable Telegram text: what failed, why, when and how to retry."""
    timestamp = _format_warsaw_clock(now or datetime.now(timezone.utc), with_seconds=True)
    details = _redact(str(exc)).replace("\n", " ")[:100]
    lines = [
        CATEGORIES[classify(exc)][1], "",
        f"🔧 Komponent: {component}",
        f"❌ Typ błędu: {error_type(exc)}",
        f"💡 Przyczyna: {error_cause(exc)}",
    ]
    if details:
        lines.append(f"📝 Szczegóły: {details}")
    lines.append(f"⏰ {timestamp}")
    if question is not None:
        retry = question if len(question) <= 300 else "[pytanie]"
        lines += ["", f"🔁 Ponów: /ask {retry}"]
    lines.append(f"ℹ️ Pełny ślad błędu: {ERROR_LOG}")
    return "\n".join(lines)


def _env_number(name: str, default: str, cast: Callable[[str], Any], minimum: float) -> Any:
    raw = os.getenv(name, default).strip() or default
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be >= {minimum:g}")
    return value


@dataclass(frozen=True)
class RetryPolicy:
    """``max_attempts`` counts all attempts; delays grow as backoff * 2**n."""

    max_attempts: int = 2
    backoff_seconds: float = 5.0

    @classmethod
    def from_env(cls) -> "RetryPolicy":
        return cls(_env_number("RETRY_MAX_ATTEMPTS", "2", int, 1),
                   _env_number("RETRY_BACKOFF_SECONDS", "5", float, 0))

    def delay(self, attempt: int) -> float:
        return self.backoff_seconds * 2 ** (attempt - 1)


def call_with_retry(
    func: Callable[[], Any], policy: RetryPolicy,
    on_retry: Callable[[BaseException, int, float], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Retry only transient errors (timeouts, connection failures)."""
    attempt = 1
    while True:
        try:
            return func()
        except Exception as exc:
            if attempt >= policy.max_attempts or classify(exc) not in TRANSIENT:
                raise
            delay = policy.delay(attempt)
            if on_retry is not None:
                on_retry(exc, attempt, delay)
            sleep(delay)
            attempt += 1


class ErrorRateMonitor:
    """Sliding one-hour error window; alerts at most once per window."""

    def __init__(self, threshold: int = 3, window: float = 3600,
                 clock: Callable[[], float] = time.monotonic, history: int = 5) -> None:
        self.threshold = threshold
        self.window = window
        self.clock = clock
        self.events: deque[float] = deque()
        self.recent: deque[dict[str, str]] = deque(maxlen=history)
        self.last_alert: float | None = None
        self.health: dict[str, Any] | None = None

    @classmethod
    def from_env(cls) -> "ErrorRateMonitor":
        return cls(_env_number("ERROR_ALERT_THRESHOLD", "3", int, 1))

    def _prune(self, now: float) -> None:
        while self.events and now - self.events[0] >= self.window:
            self.events.popleft()

    def count(self) -> int:
        self._prune(self.clock())
        return len(self.events)

    def record(self, component: str, kind: str, message: str) -> bool:
        """Store an error; True when the hourly threshold is newly exceeded."""
        now = self.clock()
        self.events.append(now)
        self._prune(now)
        self.recent.append({
            "time": _format_warsaw_clock(datetime.now(timezone.utc)),
            "component": component, "error_type": kind,
            "message": _redact(message).replace("\n", " ")[:80],
        })
        if len(self.events) > self.threshold and (
            self.last_alert is None or now - self.last_alert >= self.window
        ):
            self.last_alert = now
            return True
        return False

    def alert_text(self) -> str:
        lines = [f"🚨 Alert admina: {self.count()} błędów w ostatniej godzinie "
                 f"(próg: {self.threshold}). Ostatnie:"]
        lines += [f"- {e['time']} {e['component']}: {e['error_type']}" for e in self.recent]
        lines.append("Sprawdź /status i logs/bot_errors.log.")
        return "\n".join(lines)

    def status_text(self) -> str:
        lines = ["📊 Status bota",
                 f"Błędy w ostatniej godzinie: {self.count()} (próg alertu: >{self.threshold})"]
        if self.recent:
            lines.append("Ostatnie błędy:")
            lines += [f"- {e['time']} {e['component']}: {e['error_type']} — {e['message']}"
                      for e in reversed(self.recent)]
        else:
            lines.append("Brak błędów od uruchomienia.")
        if self.health:
            lines.append(f"Health check ({self.health['time']}):")
            lines += [f"- {name}: {status.get('status')}"
                      for name, status in self.health["services"].items()]
        return "\n".join(lines)


def check_services(services: dict[str, Any], monitor: ErrorRateMonitor | None = None) -> dict:
    """Ping each service's ``health_check`` and log the outcome."""
    results = {}
    for name, service in services.items():
        try:
            results[name] = service.health_check()
        except Exception as exc:
            results[name] = {"status": "error", "error": type(exc).__name__}
    for name, status in results.items():
        failed = status.get("status") == "error"
        (logger.error if failed else logger.info)(
            f"Health check {name}: {status.get('status')}", extra={
                "action": "health_check", "component": name,
                "error_type": "HealthCheckFailed" if failed else None,
                "cause": status.get("error"), "action_taken": "logged" if failed else None,
                "context": status,
            },
        )
    if monitor is not None:
        monitor.health = {
            "time": _format_warsaw_clock(datetime.now(timezone.utc)),
            "services": results,
        }
    return results
