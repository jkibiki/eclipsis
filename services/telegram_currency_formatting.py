"""Pure currency report presentation shared by the bot and offline preview."""

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape as escape_html
from typing import Any

from services.telegram_formatting import _length
from services.time_display import format_warsaw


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
    r"\b(?:Amundi|Xtrackers|BETA|iShares|Invesco|SPDR|MSCI|State Street|UBS)\b",
    re.IGNORECASE,
)
_FX_FUND_TERM_RE = re.compile(
    r"\b(?:UCITS|ETF|Fund|FIZ|Acc|Dist|STOXX|EMU)\b",
    re.IGNORECASE,
)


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
    return format_warsaw(value, day_only=day_only)


def _format_notowanie(value: Any) -> str:
    return format_warsaw(value)


def _report_signed_number(value: Any) -> str:
    formatted = _report_number(value)
    if formatted == "brak danych":
        return "—"
    return ("+" if Decimal(str(value)) >= 0 else "") + formatted


def _weekly_report_signed_number(value: Any) -> str:
    if value is None:
        return "—"
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return "—"
        rounded = number.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    return ("+" if rounded >= 0 else "") + f"{rounded:.0f}"


def _performance_amount(value: Any, *, currency: bool = False) -> str:
    if value is None:
        return "—"
    try:
        amount = Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    rendered = f"{amount:,.0f}".replace(",", " ")
    return rendered + (" zł" if currency else "")


def _performance_compact_amount(value: Any) -> str:
    if value is None:
        return "—"
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    if amount == 0:
        return "—"
    thousands = (amount / Decimal("1000")).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP,
    )
    if thousands == 0:
        return "0"
    return f"{thousands:,.0f}".replace(",", " ") + "k"


def _performance_percent(value: Any) -> str:
    if value is None:
        return "—"
    try:
        percent = (Decimal(str(value)) * 100).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP,
        )
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    return f"{percent:.1f}".replace(".", ",") + "%"


def _aligned_table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    widths = tuple(
        max(len(header), *(len(row[index]) for row in rows))
        for index, header in enumerate(headers)
    )
    lines = [
        " ".join(
            f"{value:<{width}}" if index == 0 else f"{value:>{width}}"
            for index, (value, width) in enumerate(zip(headers, widths))
        ),
        " ".join("-" * width for width in widths),
    ]
    lines.extend(
        " ".join(
            f"{value:<{width}}" if index == 0 else f"{value:>{width}}"
            for index, (value, width) in enumerate(zip(row, widths))
        )
        for row in rows
    )
    return "\n".join(lines)


def _format_portfolio_performance_report(payload: dict[str, Any], kind: str) -> str:
    base = _clean_text(payload.get("base_currency") or "PLN", 3)
    if kind == "results-365":
        period = payload.get("rolling_365_days") or {}
        rows = [
            (
                "Okres",
                f"{_clean_text(period.get('start') or '—', 10)} – "
                f"{_clean_text(period.get('end') or '—', 10)}",
            ),
            (
                "Portfel",
                f"{_performance_amount(period.get('value_start'), currency=True)} → "
                f"{_performance_amount(period.get('value_end'), currency=True)}",
            ),
            ("Wpłaty", _performance_amount(period.get("deposits"), currency=True)),
            ("Wypłaty", _performance_amount(period.get("withdrawals"), currency=True)),
            ("Wynik", _performance_amount(period.get("net_result"), currency=True)),
            ("XIRR", _performance_percent(period.get("xirr"))),
        ]
        lines = [
            f"Wynik · 365 dni · {base}",
            _aligned_table(("Metryka", "Wartość"), rows),
        ]
        if not period.get("complete", False):
            lines.append("⚠ Brak pełnej wyceny cen lub FX; wynik i XIRR mogą być niepełne.")
        return "\n".join(lines)

    annual = payload.get("annual") or []
    if not annual:
        return f"Wyniki roczne · {base}\nBrak danych."
    headers = (
        "Rok", "Portf", "Wpł", "Wypł", "Wynik", "XIRR", "Doch", "PIT",
    )
    value_rows = [
        (
            _clean_text(row.get("label") or "?", 12).removesuffix(" YTD"),
            _performance_compact_amount(row.get("value_end")),
            _performance_compact_amount(row.get("deposits")),
            _performance_compact_amount(row.get("withdrawals")),
            _performance_compact_amount(row.get("net_result")),
            _performance_percent(row.get("xirr")),
            _performance_compact_amount(row.get("realized_income")),
            _performance_compact_amount(row.get("tax_due")),
        )
        for row in annual
    ]

    def total(field: str) -> Decimal:
        return sum(
            (Decimal(str(row.get(field) or "0")) for row in annual),
            Decimal("0"),
        )

    all_row = (
        "ALL",
        _performance_compact_amount(annual[0].get("value_end")),
        _performance_compact_amount(total("deposits")),
        _performance_compact_amount(total("withdrawals")),
        _performance_compact_amount(total("net_result")),
        _performance_percent((payload.get("overall") or {}).get("xirr")),
        _performance_compact_amount(total("realized_income")),
        _performance_compact_amount(total("tax_due")),
    )
    table_lines = _aligned_table(headers, [all_row, *value_rows]).splitlines()
    table_lines.insert(3, table_lines[1])
    lines = [
        f"Wyniki roczne · {base}",
        *table_lines,
        f"Koszty łącznie: {_performance_amount((payload.get('overall') or {}).get('fees', total('fees')))} {base}",
    ]
    if any(not row.get("complete", False) for row in annual):
        lines.append("⚠ Brak pełnej wyceny cen lub FX; wynik i XIRR mogą być niepełne.")
    return "\n".join(lines)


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


def _fx_rate_number(value: Any) -> str:
    try:
        rate = Decimal(str(value))
        return (
            f"{rate:.8f}".rstrip("0").rstrip(".").replace(".", ",")
            if rate.is_finite() and rate > 0 else "brak danych"
        )
    except InvalidOperation:
        return "brak danych"


def _daily_fx_lines(rates: list[dict[str, Any]], *, period: bool = False) -> list[str]:
    if not rates:
        return []
    rows = []
    for rate in rates:
        price = _fx_rate_number(rate.get("end_rate" if period else "latest_rate"))
        change = _report_signed_number(rate.get("change_percent"))
        change = "brak danych" if change == "—" else change + "%"
        values = (price, change)
        if period:
            values = (_fx_rate_number(rate.get("start_rate")), *values)
        rows.append((_clean_text(rate.get("pair") or "?", 20), *values))
    headers = (
        ("Para", "Kurs od", "Kurs do", "Zmiana %") if period
        else ("Para", "Ostatni kurs", "Zmiana % (1d)")
    )
    widths = tuple(
        max(len(header), *(len(row[index]) for row in rows))
        for index, header in enumerate(headers)
    )
    return [
        "Kursy FX — zmiana w okresie raportu" if period
        else "Kursy FX — zmiana względem poprzedniego dnia",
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
        *_daily_fx_lines(
            payload.get("period_fx_rates") or []
            if "period_fx_rates" in payload else payload.get("daily_fx_rates") or [],
            period="period_fx_rates" in payload,
        ),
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


def _weekly_fx_currencies(payload: dict[str, Any], weeks: list[dict[str, Any]]) -> list[str]:
    def _keep(currency: str) -> bool:
        return bool(currency) and currency != "PLN"

    declared = [
        _clean_text(currency, 3)
        for currency in (payload.get("fx_currencies") or [])
        if _keep(_clean_text(currency, 3))
    ]
    if declared:
        return declared
    seen: set[str] = set()
    for week in weeks:
        by_currency = week.get("fx_by_currency") or {}
        if isinstance(by_currency, dict):
            seen.update(
                cleaned
                for currency in by_currency
                if _keep(cleaned := _clean_text(currency, 3))
            )
    if seen:
        return sorted(seen, key=lambda currency: (currency == "?", currency))
    # Legacy payloads with only aggregate fx_effect.
    if any(week.get("fx_effect") is not None for week in weeks):
        return ["FX"]
    return []


def _weekly_fx_values(week: dict[str, Any], currencies: list[str]) -> tuple[Any, ...]:
    by_currency = week.get("fx_by_currency") or {}
    if currencies == ["FX"] and not by_currency:
        return (week.get("fx_effect"),)
    values = []
    for currency in currencies:
        if isinstance(by_currency, dict) and currency in by_currency:
            values.append(by_currency.get(currency))
        else:
            values.append(Decimal(0))
    return tuple(values)


def _weekly_start_text(start: Any) -> str:
    if hasattr(start, "strftime"):
        return start.strftime("%d.%m.%y")
    start_text = _clean_text(start or "—", 10)
    if len(start_text) >= 10 and start_text[4] == "-":
        try:
            return datetime.fromisoformat(start_text[:10]).strftime("%d.%m.%y")
        except ValueError:
            pass
    return start_text


def _format_weekly_results_report(payload: dict[str, Any]) -> str:
    base = _clean_text(payload.get("base_currency") or "PLN", 3)
    notowanie = _format_notowanie(payload.get("notowanie"))
    weeks = payload.get("weeks") or []
    priced_weeks = [
        week for week in weeks if week.get("status") in {"priced", "partial"}
    ]
    active_total = payload.get("active_portfolio_total")
    active_total = active_total if isinstance(active_total, dict) else None
    currencies = _weekly_fx_currencies(payload, priced_weeks)
    if active_total and active_total.get("fx_by_currency"):
        currencies = sorted(set(currencies) | {
            _clean_text(currency, 3)
            for currency in active_total["fx_by_currency"]
            if _clean_text(currency, 3) != "PLN"
        })
    fx_headers = tuple(currencies) if currencies else ("FX",)
    weekly_rows = []
    for week in priced_weeks:
        label = _clean_text(week.get("week_label") or "?", 4)
        start_text = _weekly_start_text(week.get("week_start"))
        price = _weekly_report_signed_number(week.get("price_effect"))
        fx_values = tuple(
            _weekly_report_signed_number(value)
            for value in _weekly_fx_values(week, list(fx_headers))
        )
        total = _weekly_report_signed_number(week.get("total_change"))
        weekly_rows.append((label, start_text, price, *fx_values, total))

    total_row = None
    if active_total:
        complete = active_total.get("complete", False)
        total_row = (
            "TOTAL",
            _weekly_start_text(active_total.get("start")),
            _weekly_report_signed_number(active_total.get("price_effect")) if complete else "—",
            *(
                _weekly_report_signed_number(
                    (active_total.get("fx_by_currency") or {}).get(currency, Decimal(0))
                ) if complete else "—"
                for currency in fx_headers
            ),
            _weekly_report_signed_number(active_total.get("total_change")) if complete else "—",
        )
    rows = ([total_row] if total_row else []) + weekly_rows
    if not rows:
        return (
            f"Wyniki · {base}\n\nNotowanie: {notowanie}\n\n"
            + ("Brak tygodni z danymi." if weeks else "Brak tygodni w raporcie.")
        )

    # Fit many FX columns on one Telegram monospace line: no padding floors.
    value_headers = ("C", *fx_headers, "T")
    widths = (
        max(*(len(row[0]) for row in rows), len("W")),
        max(*(len(row[1]) for row in rows), len("Start")),
        *(
            max(*(len(row[index + 2]) for row in rows), len(header))
            for index, header in enumerate(value_headers)
        ),
    )
    header = _fx_table_row("W", ("Start", *value_headers), widths)
    separator = _fx_table_row("-" * widths[0], tuple("-" * width for width in widths[1:]), widths)
    lines = [
        f"Wyniki · {base}",
        "",
        f"Notowanie: {notowanie}",
        "",
        header,
        separator,
    ]
    if total_row:
        lines.append(_fx_table_row(total_row[0], total_row[1:], widths))
        if active_total and active_total.get("dividends_net_base") is not None:
            dividends = _weekly_report_signed_number(active_total["dividends_net_base"])
            prefix = _fx_table_row("DIV", ("netto",), widths[:2])
            # Share the unused C/FX space so dividends never widen the table.
            amount_width = len(separator) - len(prefix) - 1
            if len(dividends) > amount_width:
                dividends = f"{Decimal(dividends):+.0E}"
            lines.append(f"{prefix} {dividends:>{amount_width}}")
        lines.append(separator)
    lines.extend(
        _fx_table_row(row[0], row[1:], widths) for row in weekly_rows
    )
    if not weekly_rows:
        lines.append("Brak tygodni w raporcie.")
    missing = payload.get("missing_fx_pairs") or []
    added = payload.get("auto_added_fx_pairs") or []
    partial = [
        week for week in weeks
        if week.get("status") == "partial" or (
            week.get("status") == "unpriced" and week.get("unpriced_reasons")
        )
    ]
    active_missing = (active_total or {}).get("missing_prices_or_fx") or []
    if partial or missing or added or active_missing:
        lines.append("")
    if partial or missing:
        lines.append("⚠ Raport niepełny — suma tylko wycenionych pozycji w tygodniu")
    if active_missing:
        lines.append(
            "⚠ Braki totalu portfela: "
            + ", ".join(_clean_text(symbol, 20) for symbol in active_missing)
        )
    if missing:
        lines.append("⚠ Brakujące kursy FX: " + ", ".join(_clean_text(pair, 20) for pair in missing))
    if added:
        lines.append("Pary dodane: " + ", ".join(_clean_text(pair, 20) for pair in added))
    return "\n".join(lines)


def _portfolio_amount(value: Any, *, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return "—"
    if not number.is_finite():
        return "—"
    formatted = f"{number:,.{places}f}".replace(",", " ").replace(".", ",")
    return formatted


def _enrich_portfolio_item(item: dict[str, Any], catalog: dict[str, dict[str, Any]]) -> dict[str, Any]:
    symbol = _clean_text(item.get("symbol") or "?", 20)
    instrument = catalog.get(symbol) or catalog.get(_clean_text(item.get("symbol") or "", 20)) or {}
    return {
        **item,
        "symbol": symbol,
        "name": item.get("name") or instrument.get("name"),
        "asset_type": item.get("asset_type") or instrument.get("asset_type"),
    }


def _format_portfolio_report(
    payload: dict[str, Any],
    quotes: dict[str, dict[str, Any]],
    catalog_items: list[dict[str, Any]] | None = None,
) -> str:
    items = payload.get("items") or []
    total = payload.get("total")
    try:
        total_count = int(total) if total is not None else len(items)
    except (TypeError, ValueError):
        total_count = len(items)
    if not items:
        return "Portfel jest pusty — brak danych."

    catalog = {
        _clean_text(item.get("symbol") or "", 20): item
        for item in (catalog_items or [])
        if item.get("symbol")
    }
    shown = [_enrich_portfolio_item(item, catalog) for item in items[:50]]
    table_rows = []
    fetched_times = []
    name_width = _FX_NAME_WIDTH - 1
    for item in shown:
        symbol = _clean_text(item.get("symbol") or "?", 20)
        quote = quotes.get(symbol) or {}
        currency = _clean_text(
            quote.get("currency") or item.get("currency") or "?", 3,
        )
        name = _report_position_name(item)
        if len(name) > name_width:
            name = name[: name_width - 1].rstrip() + "…"
        broker = _clean_text(item.get("broker") or "—", 12)
        quantity = _portfolio_amount(item.get("quantity"), places=4)
        cost_basis = _portfolio_amount(item.get("cost_basis_base"), places=2)
        price = quote.get("display") or "—"
        mark = "✅" if quote.get("fresh") else "❌"
        fetched_at = quote.get("fetched_at")
        if isinstance(fetched_at, datetime):
            fetched_times.append(fetched_at)
        table_rows.append((name, broker, currency, quantity, cost_basis, price, mark))

    widths = (
        name_width,
        max(6, *(len(row[1]) for row in table_rows), len("Broker")),
        3,
        max(5, *(len(row[3]) for row in table_rows), len("Ilość")),
        max(9, *(len(row[4]) for row in table_rows), len("Koszt PLN")),
        max(6, *(len(row[5]) for row in table_rows), len("Cena")),
        2,
    )
    header = _fx_table_row(
        "Nazwa", ("Broker", "Wal", "Ilość", "Koszt PLN", "Cena", ""), widths,
    )
    separator = _fx_table_row(
        "-" * widths[0], tuple("-" * width for width in widths[1:]), widths,
    )
    if fetched_times:
        as_of = _format_notowanie(max(fetched_times))
    else:
        as_of = "brak danych"
    lines = [
        "Portfel",
        "",
        f"Pozycje: {len(shown)}" + (f" z {total_count}" if len(shown) < total_count else ""),
        f"Notowanie: {as_of}",
        "✅ dziś CET · ❌ starsze / brak",
        "",
        header,
        separator,
    ]
    ordered = sorted(
        table_rows,
        key=lambda row: (row[2] == "PLN", row[2] == "?", row[2], row[0].casefold(), row[1]),
    )
    for row in ordered:
        lines.append(_fx_table_row(row[0], row[1:], widths))
    if len(shown) < total_count:
        lines.append("")
        lines.append(f"Pokazano {len(shown)} z {total_count} pozycji.")
    return "\n".join(lines)
