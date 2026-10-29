"""User-facing datetimes in Europe/Warsaw (CET/CEST). Storage remains UTC."""

from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

WARSAW = ZoneInfo("Europe/Warsaw")


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def as_warsaw(value: datetime) -> datetime:
    return as_utc(value).astimezone(WARSAW)


def warsaw_today(now: datetime | None = None) -> date:
    current = now or datetime.now(timezone.utc)
    return as_warsaw(current).date()


def format_warsaw(
    value: Any,
    *,
    day_only: bool = False,
    missing: str = "brak danych",
) -> str:
    if value is None:
        return missing
    if isinstance(value, datetime):
        local = as_warsaw(value)
    elif isinstance(value, date) and not isinstance(value, datetime):
        return value.strftime("%d.%m.%Y")
    else:
        text = str(value).strip()
        if not text:
            return missing
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text[:40]
        local = as_warsaw(parsed)
    if day_only:
        return local.strftime("%d.%m.%Y")
    zone = local.tzname() or "CET"
    return f"{local.strftime('%d.%m.%Y %H:%M')} {zone}"


def format_warsaw_iso_minute(value: datetime | None, *, missing: str = "nieznany") -> str:
    if value is None:
        return missing
    local = as_warsaw(value)
    zone = local.tzname() or "CET"
    return f"{local.strftime('%Y-%m-%d %H:%M')} {zone}"
