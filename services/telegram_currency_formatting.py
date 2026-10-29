"""Pure currency report presentation shared by the bot and offline preview."""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import escape as escape_html
from typing import Any

from services.telegram_formatting import _length


MAX_MESSAGE_LENGTH = 3900


def _clean_text(value: Any, limit: int = 160) -> str:
    return str(value).replace("\r", " ").replace("\n", " ")[:limit]


def _report_number(value: Any, *, percent: bool = False) -> str:
    if value is None:
        return "brak danych"
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return "brak danych"
    if not number.is_finite():
        return "brak danych"
    if percent:
        number *= 100
    formatted = f"{number:,.2f}".replace(",", " ").replace(".", ",")
    return formatted + ("%" if percent else "")


_FX_NAME_WIDTH = 18
_FX_VALUE_WIDTH = 10
_FX_VALUE_FIELDS = ("total_change", "price_effect", "fx_effect")
_FX_ISSUER_RE = re.compile(
    r"\b(?:Amundi|Xtrackers|BETA|iShares|SPDR|MSCI|State Street|UBS)\b",
    re.IGNORECASE,
)
_FX_FUND_TERM_RE = re.compile(r"\b(?:UCITS|ETF|Fund|FIZ|Acc|Dist)\b", re.IGNORECASE)


def _currency_report_html_chunks(report: str, limit: int = MAX_MESSAGE_LENGTH) -> list[str]:
    max_content = limit - len("<pre></pre>")
    if max_content < 6:
        raise ValueError("Currency report limit is too small")
    chunks = []
    current = []
    for line in report.splitlines():
        candidate = "\n".join([*current, line])
        if current and _length(escape_html(candidate)) > max_content:
            current_text = "\n".join(current)
            chunks.append(f"<pre>{escape_html(current_text)}</pre>")
            current = []
        # Split raw text, never an HTML entity or a Unicode character.
        segment = ""
        size = 0
        for character in line:
            width = _length(escape_html(character))
            if size + width > max_content:
                chunks.append(f"<pre>{escape_html(segment)}</pre>")
                segment, size = "", 0
            segment += character
            size += width
        current.append(segment)
    if current:
        current_text = "\n".join(current)
        chunks.append(f"<pre>{escape_html(current_text)}</pre>")
    return chunks


def _currency_report_plain_chunks(report: str, limit: int = MAX_MESSAGE_LENGTH) -> list[str]:
    if limit < 2:
        raise ValueError("Currency report limit is too small")
    chunks = []
    current = ""
    size = 0
    for character in report:
        width = _length(character)
        if size + width > limit:
            chunks.append(current)
            current, size = "", 0
        current += character
        size += width
    if current:
        chunks.append(current)
    return chunks


def _report_date(value: Any, *, day_only: bool = False) -> str:
    text = _clean_text(value or "brak danych", 40)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        parsed = (
            parsed.replace(tzinfo=timezone.utc)
            if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        )
        if day_only:
            return parsed.strftime("%d.%m.%Y")
        return parsed.strftime("%d.%m.%Y %H:%M UTC")
    except ValueError:
        return text


def _report_signed_number(value: Any) -> str:
    formatted = _report_number(value)
    if formatted == "brak danych":
        return "—"
    return ("+" if Decimal(str(value)) >= 0 else "") + formatted


def _fx_values(item: dict[str, Any]) -> tuple[str, ...]:
    return tuple(_report_signed_number(item.get(field)) for field in _FX_VALUE_FIELDS)


def _fx_table_row(name: str, values: tuple[str, ...], widths: tuple[int, ...]) -> str:
    if len(name) > widths[0]:
        name = name[:widths[0] - 1].rstrip() + "…"
    return " ".join(
        f"{value:{'<' if index == 0 else '>'}{width}}"
        for index, (value, width) in enumerate(zip((name, *values), widths))
    )


def _report_position_name(position: dict[str, Any]) -> str:
    symbol = _clean_text(position.get("symbol") or "?", 20)
    if _clean_text(position.get("asset_type") or "").upper() == "STOCK":
        return symbol
    name = _clean_text(position.get("name") or symbol)
    name = _FX_ISSUER_RE.sub(" ", name)
    name = _FX_FUND_TERM_RE.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip(" .-") or symbol
    if len(name) > _FX_NAME_WIDTH:
        return name[:_FX_NAME_WIDTH - 1].rstrip() + "…"
    return name


def _daily_fx_lines(rates: list[dict[str, Any]]) -> list[str]:
    if not rates:
        return []
    rows = []
    for rate in rates:
        try:
            latest = Decimal(str(rate.get("latest_rate")))
            price = (
                f"{latest:.8f}".rstrip("0").rstrip(".").replace(".", ",")
                if latest.is_finite() and latest > 0 else "brak danych"
            )
        except InvalidOperation:
            price = "brak danych"
        change = _report_signed_number(rate.get("change_percent"))
        change = "brak danych" if change == "—" else change + "%"
        rows.append((_clean_text(rate.get("pair") or "?", 20), price, change))
    headers = ("Para", "Ostatni kurs", "Zmiana % (1d)")
    widths = tuple(
        max(len(header), *(len(row[index]) for row in rows))
        for index, header in enumerate(headers)
    )
    return [
        "Kursy FX — zmiana względem poprzedniego dnia",
        _fx_table_row(headers[0], headers[1:], widths),
        *(_fx_table_row(row[0], row[1:], widths) for row in rows),
        "",
    ]


def _format_fx_impact_report(payload: dict[str, Any]) -> str:
    base = _clean_text(payload.get("base_currency") or "PLN", 3)
    period = payload.get("period") or {}
    start = _report_date(period.get("from"), day_only=True)
    end = _report_date(period.get("to"), day_only=True)
    total = payload.get("total")
    if total is None:
        return f"Wpływ FX · {base}\n\nOkres: {start} → {end}\n\nBrak pozycji w raporcie."

    positions = payload.get("positions") or []
    groups = payload.get("by_currency") or []
    table_values = [
        _fx_values(item)
        for item in [total, *groups, *(
            position for position in positions if position.get("status") == "priced"
        )]
    ]
    # Keep every value intact, widening overflowing columns for the entire report.
    widths = (_FX_NAME_WIDTH, *(
        max(_FX_VALUE_WIDTH, *(len(values[index]) for values in table_values))
        for index in range(len(_FX_VALUE_FIELDS))
    ))
    header = _fx_table_row("Nazwa", ("Δ", "C", "FX"), widths)
    separator = _fx_table_row("-" * widths[0], tuple("-" * width for width in widths[1:]), widths)
    lines = [
        f"Wpływ FX · {base}",
        "",
        f"Okres: {start} → {end}",
        "",
        f"Suma: {_report_number(total.get('value_start'))} → "
        f"{_report_number(total.get('value_end'))} {base}",
        "",
        *_daily_fx_lines(payload.get("daily_fx_rates") or []),
        header,
        _fx_table_row("Suma", _fx_values(total), widths),
        separator,
    ]
    positions_by_currency: dict[str, list[dict[str, Any]]] = {}
    for position in positions:
        currency = _clean_text(position.get("currency") or "?", 3)
        positions_by_currency.setdefault(currency, []).append(position)
    summaries = {
        _clean_text(group.get("currency") or "?", 3): group
        for group in groups
    }
    currencies = sorted(
        set(positions_by_currency) | set(summaries),
        key=lambda currency: (currency == "PLN", currency == "?", currency),
    )
    for currency in currencies:
        group = summaries.get(currency, {})
        lines.append(_fx_table_row(currency, _fx_values(group), widths))

    if currencies:
        lines.extend(["", header, separator])

    for currency in currencies:
        if currency != currencies[0]:
            lines.append("")
        group = summaries.get(currency, {})
        lines.append(_fx_table_row(currency, _fx_values(group), widths))
        lines.append(separator)
        group_positions = sorted(
            positions_by_currency.get(currency, []),
            key=lambda item: _report_position_name(item).casefold(),
        )
        for position in group_positions:
            if position.get("status") != "priced":
                values = ("—", "—", "—")
            else:
                values = _fx_values(position)
            lines.append(_fx_table_row(_report_position_name(position), values, widths))

    reasons = payload.get("unpriced_reasons") or []
    missing = payload.get("missing_fx_pairs") or []
    added = payload.get("auto_added_fx_pairs") or []
    if reasons or missing or added:
        lines.append("")
    if reasons or missing:
        lines.append("⚠ Raport niepełny — suma tylko wycenionych pozycji")
    positions_by_symbol = {
        _clean_text(position.get("symbol") or "?", 20): position
        for position in positions
    }
    for item in reasons:
        symbol = _clean_text(item.get("symbol") or "?", 20)
        details = ", ".join(_clean_text(reason) for reason in item.get("reasons", []))
        position = positions_by_symbol.get(symbol, {})
        currency = _clean_text(position.get("currency") or "?", 3)
        lines.append(
            f"⚠ {symbol} ({currency}): "
            f"{details or 'brak wyceny'}"
        )
    if missing:
        lines.append("⚠ Brakujące kursy FX: " + ", ".join(_clean_text(pair, 20) for pair in missing))
    if added:
        lines.append("Pary dodane: " + ", ".join(_clean_text(pair, 20) for pair in added))
    return "\n".join(lines)


def _exposure_value(item: dict[str, Any]) -> str:
    formatted = _report_number(item.get("value"))
    return "—" if formatted == "brak danych" else formatted


def _exposure_share(item: dict[str, Any]) -> str:
    if item.get("share") is None:
        return "—"
    formatted = _report_number(item.get("share"), percent=True)
    return "—" if formatted == "brak danych" else formatted


def _exposure_values(item: dict[str, Any]) -> tuple[str, str]:
    return _exposure_value(item), _exposure_share(item)


def _exposure_portfolio_result(
    total: dict[str, Any], positions: list[dict[str, Any]], base: str,
) -> str:
    priced = [position for position in positions if position.get("status") == "priced"]
    if not priced or any(position.get("value_start") is None for position in priced):
        return "Wynik: brak danych"
    change = total.get("total_change")
    start_value = total.get("value_start")
    absolute = _report_signed_number(change)
    try:
        start_number = Decimal(str(start_value))
        change_number = Decimal(str(change))
    except (InvalidOperation, TypeError):
        return f"Wynik: {absolute} {base}"
    if not start_number.is_finite() or start_number == 0 or not change_number.is_finite():
        return f"Wynik: {absolute} {base} (—)"
    percent = _report_signed_number(change_number / start_number * Decimal(100))
    return f"Wynik: {absolute} {base} ({percent}%)"


def _format_exposure_report(payload: dict[str, Any]) -> str:
    base = _clean_text(payload.get("base_currency") or "PLN", 3)
    period = payload.get("period") or {}
    as_of = _report_date(period.get("to"), day_only=True)
    total = payload.get("total")
    if total is None:
        return f"Ekspozycja · {base}\n\n{as_of}\n\nBrak pozycji w raporcie."

    positions = payload.get("positions") or []
    groups = payload.get("by_currency") or []
    table_values = [
        _exposure_values(item)
        for item in [total, *groups, *(
            position for position in positions if position.get("status") == "priced"
        )]
    ]
    widths = (_FX_NAME_WIDTH, *(
        max(_FX_VALUE_WIDTH, *(len(values[index]) for values in table_values))
        for index in range(2)
    ))
    header = _fx_table_row("Nazwa", ("Wartość", "Udział"), widths)
    separator = _fx_table_row("-" * widths[0], tuple("-" * width for width in widths[1:]), widths)
    lines = [
        f"Ekspozycja · {base}",
        "",
        as_of,
        "",
        f"Suma: {_report_number(total.get('value'))} {base}",
        _exposure_portfolio_result(total, positions, base),
        "",
        header,
        _fx_table_row("Suma", _exposure_values(total), widths),
        separator,
    ]
    positions_by_currency: dict[str, list[dict[str, Any]]] = {}
    for position in positions:
        currency = _clean_text(position.get("currency") or "?", 3)
        positions_by_currency.setdefault(currency, []).append(position)
    summaries = {
        _clean_text(group.get("currency") or "?", 3): group
        for group in groups
    }
    currencies = sorted(
        set(positions_by_currency) | set(summaries),
        key=lambda currency: (currency == "PLN", currency == "?", currency),
    )
    for currency in currencies:
        group = summaries.get(currency, {})
        lines.append(_fx_table_row(currency, _exposure_values(group), widths))

    if currencies:
        lines.extend(["", header, separator])

    for currency in currencies:
        if currency != currencies[0]:
            lines.append("")
        group = summaries.get(currency, {})
        lines.append(_fx_table_row(currency, _exposure_values(group), widths))
        lines.append(separator)
        group_positions = sorted(
            positions_by_currency.get(currency, []),
            key=lambda item: _report_position_name(item).casefold(),
        )
        for position in group_positions:
            if position.get("status") != "priced":
                values = ("—", "—")
            else:
                values = _exposure_values(position)
            lines.append(_fx_table_row(_report_position_name(position), values, widths))

    reasons = payload.get("unpriced_reasons") or []
    missing = payload.get("missing_fx_pairs") or []
    added = payload.get("auto_added_fx_pairs") or []
    if reasons or missing or added:
        lines.append("")
    if reasons or missing:
        lines.append("⚠ Raport niepełny — suma tylko wycenionych pozycji")
    positions_by_symbol = {
        _clean_text(position.get("symbol") or "?", 20): position
        for position in positions
    }
    for item in reasons:
        symbol = _clean_text(item.get("symbol") or "?", 20)
        details = ", ".join(_clean_text(reason) for reason in item.get("reasons", []))
        position = positions_by_symbol.get(symbol, {})
        currency = _clean_text(position.get("currency") or "?", 3)
        lines.append(
            f"⚠ {symbol} ({currency}): "
            f"{details or 'brak wyceny'}"
        )
    if missing:
        lines.append("⚠ Brakujące kursy FX: " + ", ".join(_clean_text(pair, 20) for pair in missing))
    if added:
        lines.append("Pary dodane: " + ", ".join(_clean_text(pair, 20) for pair in added))
    return "\n".join(lines)


def _format_currency_report(payload: dict[str, Any], kind: str) -> str:
    if kind == "fx":
        return _format_fx_impact_report(payload)
    return _format_exposure_report(payload)
