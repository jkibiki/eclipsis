"""Synchronous, provider-neutral contracts for the polling bot."""

from abc import ABC, abstractmethod


class ServiceError(RuntimeError):
    """An unavailable engine or failed request, with a safe error category.

    ``component`` names the adapter that failed and ``cause`` is a short,
    user-safe explanation (for example popup detection on a timeout).
    """

    def __init__(self, message: str, kind: str = "unavailable", *,
                 component: str | None = None, cause: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.component = component
        self.cause = cause


# Typed errors also inherit the matching builtin, so ``except TimeoutError``,
# ``except ConnectionError`` etc. work for callers that do not know ServiceError.
class ServiceTimeoutError(ServiceError, TimeoutError):
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, "timeout", **kwargs)


class AuthenticationError(ServiceError):
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, "auth", **kwargs)


class ServiceConnectionError(ServiceError, ConnectionError):
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, "connection", **kwargs)


class OutOfMemoryError(ServiceError, MemoryError):
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, "oom", **kwargs)


class InvalidInputError(ServiceError, ValueError):
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, "input", **kwargs)


_TYPED_ERRORS = {
    "timeout": ServiceTimeoutError, "auth": AuthenticationError,
    "connection": ServiceConnectionError, "oom": OutOfMemoryError,
    "input": InvalidInputError,
}


def service_error(message: str, kind: str, **kwargs) -> ServiceError:
    """Build the most specific ServiceError subclass for ``kind``."""
    typed = _TYPED_ERRORS.get(kind)
    return typed(message, **kwargs) if typed else ServiceError(message, kind, **kwargs)


class WebSearchEngine(ABC):
    @abstractmethod
    def ask(self, question: str) -> str:
        """Return a nonempty answer or raise ServiceError; never mutate bot state."""

    def ask_with_instructions(self, question: str, instructions: str) -> str:
        return self.ask(f"{instructions}\n\n{question}")

    def health_check(self) -> dict:
        """Cheap availability probe; never raises."""
        return {"status": "unknown"}


class LocalLLMService(ABC):
    @abstractmethod
    def format_response(self, text: str, prompt: str) -> str:
        """Format untrusted source text using instructions, or raise ServiceError."""

    def health_check(self) -> dict:
        """Cheap availability probe; never raises."""
        return {"status": "unknown"}
