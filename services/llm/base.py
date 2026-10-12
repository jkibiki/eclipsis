"""Synchronous, provider-neutral contracts for the polling bot."""

from abc import ABC, abstractmethod


class ServiceError(RuntimeError):
    """An unavailable engine or failed request, with a safe error category."""

    def __init__(self, message: str, kind: str = "unavailable") -> None:
        super().__init__(message)
        self.kind = kind


class WebSearchEngine(ABC):
    @abstractmethod
    def ask(self, question: str) -> str:
        """Return a nonempty answer or raise ServiceError; never mutate bot state."""


class LocalLLMService(ABC):
    @abstractmethod
    def format_response(self, text: str, prompt: str) -> str:
        """Format untrusted source text using instructions, or raise ServiceError."""
