"""Fail-closed model selection for verified Google Search allowance pools."""

import math
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from .base import ServiceError
from .cloud_monitoring import CloudMonitoringReader


class SearchAllowanceUnavailable(ServiceError):
    def __init__(self, message: str) -> None:
        super().__init__(
            message, "quota", component="GeminiSearchTierRouter",
            cause="Darmowy limit Google Search jest nieznany; zapytanie nie zostało wysłane",
        )


@dataclass(frozen=True)
class TierSelection:
    tier: str
    model: str
    remaining: int
    observed_at: datetime


def select_search_tier(
    allowances: dict, models: dict[str, str], now: datetime,
    max_age: float = 900, margins: dict[str, int] | None = None,
) -> TierSelection:
    """Select monthly, then daily, stopping at the first unknown or stale pool."""
    margins = margins or {}
    if not math.isfinite(max_age) or max_age <= 0:
        raise SearchAllowanceUnavailable("Allowance freshness threshold is invalid")
    if any(
        not isinstance(margin, int) or isinstance(margin, bool) or margin < 0
        for margin in margins.values()
    ):
        raise SearchAllowanceUnavailable("Allowance safety margin is invalid")
    if now.utcoffset() is None:
        raise SearchAllowanceUnavailable("Current time must include a timezone")
    now = now.astimezone(timezone.utc)
    for tier in ("monthly", "daily"):
        allowance = allowances.get(tier)
        if not isinstance(allowance, dict) or allowance.get("verified") is not True:
            reason = allowance.get("reason") if isinstance(allowance, dict) else None
            raise SearchAllowanceUnavailable(
                reason or f"{tier} free Search allowance is unknown; refusing to send"
            )
        observed_at = allowance.get("observed_at")
        if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
            raise SearchAllowanceUnavailable(f"{tier} allowance has no observation timestamp")
        age = (now - observed_at.astimezone(timezone.utc)).total_seconds()
        if age < 0 or age > max_age:
            raise SearchAllowanceUnavailable(f"{tier} allowance sample is stale or from the future")
        remaining = allowance.get("remaining")
        if not isinstance(remaining, int) or isinstance(remaining, bool) or remaining < 0:
            raise SearchAllowanceUnavailable(f"{tier} remaining allowance is invalid or unknown")
        if remaining <= margins.get(tier, 0):
            continue
        model = models.get(tier, "").strip()
        if not model:
            raise SearchAllowanceUnavailable(f"No model is configured for the {tier} pool")
        return TierSelection(tier, model, remaining, observed_at)
    raise SearchAllowanceUnavailable("No verified free Search allowance remains in either pool")


class GeminiSearchTierRouter:
    def __init__(
        self, reader: CloudMonitoringReader | None = None, models: dict[str, str] | None = None,
        max_age: float = 900, margins: dict[str, int] | None = None,
    ) -> None:
        self.reader = reader or CloudMonitoringReader.from_env()
        self.models = models or {
            "monthly": os.getenv("GEMINI_SEARCH_MONTHLY_MODEL", "").strip(),
            "daily": os.getenv("GEMINI_SEARCH_DAILY_MODEL", "").strip(),
        }
        self.max_age = max_age
        self.margins = margins or {
            "monthly": int(os.getenv("GEMINI_SEARCH_MONTHLY_MARGIN", "100")),
            "daily": int(os.getenv("GEMINI_SEARCH_DAILY_MARGIN", "25")),
        }

    @classmethod
    def from_env(cls, reader=None):
        try:
            max_age = float(os.getenv("GEMINI_MONITORING_MAX_AGE_SECONDS", "900"))
            margins = {
                "monthly": int(os.getenv("GEMINI_SEARCH_MONTHLY_MARGIN", "100")),
                "daily": int(os.getenv("GEMINI_SEARCH_DAILY_MARGIN", "25")),
            }
        except ValueError:
            raise ValueError("Gemini search router margins and freshness must be numeric") from None
        if not math.isfinite(max_age) or max_age <= 0 or any(
            value < 0 for value in margins.values()
        ):
            raise ValueError("Gemini search router settings must be positive/non-negative")
        return cls(reader=reader, max_age=max_age, margins=margins)

    def select_model(self) -> TierSelection:
        allowances = self.reader.search_allowances()
        return select_search_tier(
            allowances, self.models, datetime.now(timezone.utc), self.max_age, self.margins,
        )
