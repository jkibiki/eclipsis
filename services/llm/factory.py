"""Explicit plugin registries; configuration never imports arbitrary modules."""

import os
import math
from time import perf_counter

from services.logging_config import get_logger
from .base import LocalLLMService, ServiceError, WebSearchEngine
from .gemini_service import CopilotWebSearchEngine, GeminiWebSearchEngine
from .gemini_api_service import GeminiAPIWebSearchEngine
from .ollama_service import LMStudioLLMService, OllamaLLMService
from .usage_ledger import search_purpose


WEB_SEARCH_ENGINES = {
    "gemini": GeminiAPIWebSearchEngine,
    "gemini_browser": GeminiWebSearchEngine,
    "copilot": CopilotWebSearchEngine,
}
LOCAL_LLM_ENGINES = {"ollama": OllamaLLMService, "lm_studio": LMStudioLLMService}


def _create(registry, name):
    constructor = registry.get(name)
    if constructor is None:
        raise ServiceError(f"Unsupported engine: {name}", "configuration")
    try:
        return constructor()
    except (ValueError, OSError, ImportError) as exc:
        raise ServiceError(f"Engine configuration unavailable: {name}", "configuration") from exc


class _ConfiguredSearch(WebSearchEngine):
    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback
        self.last_response_metadata = None

    @property
    def google_search(self):
        return (
            self.primary == "gemini"
            and os.getenv("GEMINI_API_GOOGLE_SEARCH", "false").strip().lower()
            in {"1", "true", "yes"}
        )

    @property
    def strict_search_router(self):
        return (
            self.primary == "gemini"
            and os.getenv("GEMINI_SEARCH_ROUTER_ENABLED", "false").strip().lower()
            in {"1", "true", "yes"}
        )

    def ask(self, question: str) -> str:
        return self._ask(question)

    def ask_with_instructions(self, question: str, instructions: str) -> str:
        return self._ask(question, instructions)

    def _ask(self, question: str, instructions: str | None = None) -> str:
        self.last_response_metadata = None

        def ask_with_metadata(engine_name):
            engine = _create(WEB_SEARCH_ENGINES, engine_name)
            if instructions is None:
                answer = engine.ask(question)
            else:
                answer = engine.ask_with_instructions(question, instructions)
            self.last_response_metadata = getattr(engine, "last_response_metadata", None)
            return answer

        if self.strict_search_router:
            return ask_with_metadata(self.primary)
        try:
            return ask_with_metadata(self.primary)
        except ServiceError as exc:
            if exc.kind in {"search_budget", "usage_storage"}:
                raise
            get_logger("web_search").warning("Search engine unavailable", extra={
                "action": "fallback", "context": {
                    "engine": self.primary, "fallback": self.fallback,
                    "error_kind": exc.kind,
                },
            })
            fallback = WEB_SEARCH_ENGINES.get(self.fallback)
            if (not self.fallback or self.fallback == self.primary
                    or getattr(fallback, "browser_based", False)):
                raise
            return ask_with_metadata(self.fallback)

    def health_check(self) -> dict:
        try:
            return _create(WEB_SEARCH_ENGINES, self.primary).health_check()
        except ServiceError as exc:
            return {"status": "error", "engine": self.primary, "error": exc.kind}


class GeminiIntentLLM(LocalLLMService):
    engine = "gemini"

    def format_response(self, text: str, prompt: str) -> str:
        engine = GeminiAPIWebSearchEngine(
            models=[os.getenv("TELEGRAM_INTENT_GEMINI_MODEL", "gemini-3.1-flash-lite")],
            timeout=float(os.getenv("TELEGRAM_INTENT_GEMINI_TIMEOUT", "15")),
            google_search=False, search_router_enabled=False,
        )
        with search_purpose("intent_parse"):
            return engine.ask_with_instructions(text, prompt)


class _ConfiguredLLM(LocalLLMService):
    def __init__(self, primary, fallback, json_output=False, timeout=None):
        self.primary, self.fallback = primary, fallback
        self.json_output = json_output
        self.read_only_classifier = json_output and primary == "ollama"
        if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("LLM timeout must be finite and positive")
        self.timeout = timeout

        # Last formatting failure hidden by the raw-text passthrough, for notifications.
        self.last_error: ServiceError | None = None
        self.last_response_from_model = False
        self.last_attempts = []

    def format_response(self, text: str, prompt: str) -> str:
        self.last_error = None
        self.last_response_from_model = False
        self.last_attempts = []
        for name in dict.fromkeys((self.primary, self.fallback)):
            if not name or name == "none":
                continue
            started = perf_counter()
            try:
                adapter = _create(LOCAL_LLM_ENGINES, name)
                if isinstance(adapter, OllamaLLMService) and self.timeout is not None:
                    adapter.timeout = self.timeout
                if isinstance(adapter, OllamaLLMService) and adapter.engine == "ollama":
                    adapter.json_output = self.json_output
                answer = adapter.format_response(text, prompt)
                self.last_response_from_model = True
                self.last_attempts.append({
                    "engine": name, "latency_ms": round((perf_counter() - started) * 1000),
                })
                return answer
            except ServiceError as exc:
                self.last_error = exc
                self.last_attempts.append({
                    "engine": name, "error_type": type(exc).__name__, "error_kind": exc.kind,
                    "latency_ms": round((perf_counter() - started) * 1000),
                })
                get_logger("llm").warning("Formatting unavailable; trying fallback", extra={
                    "action": "fallback", "context": {
                        "engine": name, "error_kind": exc.kind,
                    },
                })
        get_logger("llm").warning("Returning original web answer", extra={"action": "passthrough"})
        return text

    def health_check(self) -> dict:
        if not self.primary or self.primary == "none":
            return {"status": "disabled"}
        try:
            return _create(LOCAL_LLM_ENGINES, self.primary).health_check()
        except ServiceError as exc:
            return {"status": "error", "engine": self.primary, "error": exc.kind}


def web_search_factory(engine: str | None = None) -> WebSearchEngine:
    return _ConfiguredSearch(
        (engine or os.getenv("WEB_SEARCH_ENGINE", "gemini")).strip().lower(),
        os.getenv("WEB_SEARCH_FALLBACK", "").strip().lower(),
    )


def llm_factory(engine: str | None = None, *, json_output: bool = False,
                timeout: float | None = None) -> LocalLLMService:
    return _ConfiguredLLM(
        (engine or os.getenv("LOCAL_LLM_ENGINE", "none")).strip().lower(),
        os.getenv("LOCAL_LLM_FALLBACK", "").strip().lower(),
        json_output=json_output,
        timeout=timeout,
    )
