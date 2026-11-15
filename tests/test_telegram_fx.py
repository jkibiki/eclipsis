from copy import deepcopy
from html import unescape

import httpx
import pytest

from telegram_bot import (
    BackendClient, BackendError, Confirmations, _currency_report_intent,
    _format_currency_report, handle_message,
)
from services.telegram_currency_formatting import (
    _format_portfolio_performance_report, _format_weekly_results_report,
    _performance_compact_amount,
)
from test_telegram_bot import FakeTelegram, telegram_message


def report(kind="fx"):
    numbers = {
        "value_start": "4000", "value_end": "4620", "price_effect": "400",
        "fx_effect": "220", "total_change": "620",
    } if kind == "fx" else {"value": "4620"}
    return {
        "base_currency": "PLN",
        "period": {"from": "2026-10-01T12:00:00Z", "to": "2026-10-26T12:00:00Z"},
        "positions": [{
            "symbol": "VWCE", "name": "Vanguard & Global ETF",
            "status": "priced", "currency": "EUR",
            "fallback_used": True, **numbers,
        }],
        "by_currency": [{"currency": "EUR", "share": "1", **numbers}],
        "total": numbers,
        "missing_fx_pairs": [], "auto_added_fx_pairs": ["EUR/PLN"],
        "unpriced_reasons": [],
    }


def results_report():
    return {
        "base_currency": "PLN",
        "notowanie": "2026-10-29T15:30:00Z",
        "fx_currencies": ["EUR", "USD"],
        "weeks": [
            {
                "week_label": "W44",
                "week_start": "2026-10-26",
                "price_effect": "1234.50",
                "fx_effect": "-30.25",
                "fx_by_currency": {"EUR": "-10.25", "USD": "-20"},
                "total_change": "1204.25",
                "status": "priced",
                "unpriced_reasons": [],
            },
            {
                "week_label": "W43",
                "week_start": "2026-10-19",
                "price_effect": "10",
                "fx_effect": "5",
                "fx_by_currency": {"EUR": "2", "USD": "3"},
                "total_change": "15",
                "status": "priced",
                "unpriced_reasons": [],
            },
        ],
        "missing_fx_pairs": [],
        "auto_added_fx_pairs": [],
    }


class ReportBackend:
    def __init__(self, payload=None, error=None, refresh_error=None, refresh_summary=None):
        self.payload = payload
        self.error = error
        self.refresh_error = refresh_error
        self.refresh_summary = refresh_summary or {"refreshed": ["AAPL"], "failed": []}
        self.calls = []

    def refresh_now(self):
        self.calls.append("refresh_now")
        if self.refresh_error:
            raise self.refresh_error
        return deepcopy(self.refresh_summary)

    def _report(self, kind):
        self.calls.append(kind)
        if self.error:
            raise self.error
        if self.payload is not None:
            return deepcopy(self.payload)
        if kind in {"results", "ledger-results"}:
            return deepcopy(results_report())
        return deepcopy(report(kind))

    def fx_impact(self):
        return self._report("fx")

    def currency_exposure(self):
        return self._report("exposure")

    def weekly_results(self):
        return self._report("results")

    def weekly_ledger_results(self):
        return self._report("ledger-results")

    def portfolio_performance(self):
        self.calls.append("performance")
        if self.error:
            raise self.error
        return deepcopy(self.payload or {
            "base_currency": "PLN",
            "rolling_365_days": {
                "start": "2025-11-09", "end": "2026-11-09",
                "value_start": "1000", "value_end": "1200",
                "deposits": "100", "withdrawals": "0",
                "net_result": "100", "xirr": "0.08", "complete": True,
            },
            "annual": [{
                "label": "2026 YTD", "value_start": "1000", "value_end": "1200",
                "deposits": "100", "withdrawals": "0", "net_result": "100",
                "fees": "0", "xirr": "0.08", "realized_income": "50", "tax_due": "9.5",
                "tax_paid": "0", "tax_remaining": "9.5", "complete": True,
            }],
            "overall": {"xirr": "0.08", "fees": "0"},
        })


@pytest.mark.parametrize("text,kind", [
    ("podaj mi wpływ fx", "fx"),
    ("podaj mi wplyw fx", "fx"),
    ("  PODAJ  MI  WPŁYW  FX! ", "fx"),
    ("daj mi raport wpływu FX", "fx"),
    ("daj mi raport ekspozycji na waluty", "exposure"),
    ("pokaż mi ekspozycję na waluty", "exposure"),
    ("pokaz mi ekspozycje na waluty", "exposure"),
    ("daj mi raport ekspozycji walutowej", "exposure"),
    ("podaj mi wyniki", "ledger-results"),
    ("pokaż wyniki tygodniowe", "ledger-results"),
    ("results", "ledger-results"),
    ("podaj wyniki z ledgera", "ledger-results"),
    ("wyniki inwestycji z ledgera", "ledger-results"),
    ("pokaż wyniki inwestycji z nowego ledgera", "ledger-results"),
    ("/fx", "fx"),
    ("/fx@eclipsis", "fx"),
    ("/exposure", "exposure"),
    ("/exposure@eclipsis", "exposure"),
    ("/results-ledger", "ledger-results"),
    ("/results-ledger@eclipsis", "ledger-results"),
    ("/results_ledger", "ledger-results"),
    ("/results-365", "performance-365"),
    ("/results_365", "performance-365"),
    ("/results-yearly", "performance-yearly"),
    ("/results_yearly", "performance-yearly"),
    ("/ask podaj mi wplyw fx", "fx"),
    ("/ask daj mi raport ekspozycji na waluty", "exposure"),
    ("/ask podaj wyniki", "ledger-results"),
])
def test_reports_route_before_any_llm_or_confirmation(monkeypatch, text, kind):
    def forbidden(*args, **kwargs):
        pytest.fail("Report must not use intent models, search, or LLM formatting")

    monkeypatch.setattr("telegram_bot._propose_natural_action", forbidden)
    monkeypatch.setattr("telegram_bot._ask_question", forbidden)
    monkeypatch.setattr("telegram_bot.llm_factory", forbidden)
    monkeypatch.setattr("telegram_bot.web_search_factory", forbidden)
    monkeypatch.setattr("telegram_bot.GeminiIntentLLM", forbidden)
    backend, telegram = ReportBackend(), FakeTelegram()
    handle_message(
        telegram_message(text), 42, backend, telegram,
        llm=object(), web_search=object(), intent_parser=object(),
    )
    expected_calls = {
        "fx": ["refresh_now", "fx"],
        "exposure": ["exposure"],
        "ledger-results": ["ledger-results"],
        "performance-365": ["performance"],
        "performance-yearly": ["performance"],
    }[kind]
    assert backend.calls == expected_calls
    assert telegram.messages
    answer = telegram.messages[-1][1]
    if kind == "fx":
        assert "Wpływ FX" in answer
        assert "Odświeżam ceny przed raportem FX" in telegram.messages[0][1]
        assert "01.10.2026" in answer and "26.10.2026" in answer
        assert "4 620,00" in answer
        assert "Vanguard &amp; Global" in answer
        assert "VWCE" not in answer
        assert "Pary dodane: EUR/PLN" in answer
    elif kind == "exposure":
        assert "Ekspozycja" in answer
        assert "26.10.2026" in answer
        assert "Okres:" not in answer
        assert "Wynik: brak danych" in answer
        assert "4 620,00" in answer
        assert "Vanguard &amp; Global" in answer
        assert "VWCE" not in answer
        assert "Pary dodane: EUR/PLN" in answer
    elif kind in {"results", "ledger-results"}:
        assert "Wyniki" in answer
        assert "Notowanie:" in answer
        assert "W44" in answer and "26.10.26" in answer
        assert "W43" in answer and "19.10.26" in answer
        assert "2026" not in answer.split("Notowanie:")[0]
        assert "C EUR USD" in answer and "T" in answer
        assert "W44 26.10.26 +1235 -10 -20 +1204" in answer
        assert "1 235" not in answer
        assert "EUR" in answer and "USD" in answer
        assert "PLN" not in answer.split("Notowanie:")[-1].split("\n", 1)[-1]
        assert "+2" in answer and "+3" in answer
        assert "-10" in answer and "-20" in answer
        assert "UTC" not in answer
    elif kind == "performance-365":
        assert "Wynik · 365 dni" in answer
        assert "Metryka" in answer and "Wartość" in answer
        assert "Wpłaty" in answer and "XIRR" in answer
        assert "1 000 zł → 1 200 zł" in answer
        assert "8,0%" in answer
    elif kind == "performance-yearly":
        assert "ALL" in answer
        assert "Portf" in answer and "Koszty łącznie" in answer and "PIT" in answer
        assert "2026 YTD" not in answer
        assert "Zapł./poz." not in answer
        assert "Wartość i wynik" not in answer
        assert "XIRR i podatki" not in answer
    assert "12:00 UTC" not in answer
    assert all(markup is None for markup in telegram.markups)
    assert telegram.parse_modes[-1] == "HTML"
    assert all(mode is None for mode in telegram.parse_modes[:-1])


def test_365_performance_report_uses_two_column_table():
    payload = {
        "base_currency": "PLN",
        "rolling_365_days": {
            "start": "2025-11-10", "end": "2026-11-10",
            "value_start": "48804.95", "value_end": "124843.85",
            "deposits": "190094", "withdrawals": "137191",
            "net_result": "24512", "xirr": "0.28068", "complete": True,
        },
    }

    answer = _format_portfolio_performance_report(payload, "results-365")
    lines = answer.splitlines()

    assert lines[1].split() == ["Metryka", "Wartość"]
    assert lines[3].split(maxsplit=1) == ["Okres", "2025-11-10 – 2026-11-10"]
    assert lines[4].split(maxsplit=1) == ["Portfel", "48 805 zł → 124 844 zł"]
    assert all(len(line.split(maxsplit=1)) == 2 for line in lines[3:9])


@pytest.mark.parametrize(("active_total", "expected"), [
    ({
        "start": "2016-01-02", "price_effect": "500.00", "fx_by_currency": {},
        "total_change": "500.00", "complete": True, "missing_prices_or_fx": [],
    }, ["TOTAL", "02.01.16", "+500", "+0", "+500"]),
    ({
        "start": "2016-01-02", "complete": False, "missing_prices_or_fx": ["LONG"],
    }, ["TOTAL", "02.01.16", "—", "—", "—"]),
])
def test_weekly_ledger_report_shows_total_row_without_week_rows(active_total, expected):
    answer = _format_weekly_results_report({
        "base_currency": "PLN", "weeks": [],
        "active_portfolio_total": active_total,
    })
    lines = answer.splitlines()

    assert lines[4].split()[:4] == ["W", "Start", "C", "FX"]
    assert lines[6].split() == expected
    assert "Brak tygodni w raporcie." in answer


def test_weekly_ledger_report_places_lifetime_total_before_week_rows():
    answer = _format_weekly_results_report({
        "base_currency": "PLN",
        "notowanie": "2026-11-10T12:00:00Z",
        "fx_currencies": ["EUR", "GBP", "JPY", "USD"],
        "active_portfolio_total": {
            "start": "2016-01-02", "price_effect": "1552",
            "fx_by_currency": {
                "EUR": "-42", "GBP": "-14", "JPY": "-29", "USD": "0",
            },
            "total_change": "1467", "complete": True,
            "missing_prices_or_fx": [],
        },
        "weeks": [{
            "week_label": "W46", "week_start": "2026-11-09",
            "price_effect": "1552", "fx_by_currency": {
                "EUR": "-42", "GBP": "-14", "JPY": "-29", "USD": "0",
            },
            "total_change": "1467", "status": "priced",
        }],
    })
    lines = answer.splitlines()

    assert lines[4].split() == ["W", "Start", "C", "EUR", "GBP", "JPY", "USD", "T"]
    assert lines[6].split() == ["TOTAL", "02.01.16", "+1552", "-42", "-14", "-29", "+0", "+1467"]
    assert set(lines[7].replace(" ", "")) == {"-"}
    assert lines[8].split() == ["W46", "09.11.26", "+1552", "-42", "-14", "-29", "+0", "+1467"]


@pytest.mark.parametrize(("dividends", "wide", "narrow"), [
    ("0", "+0", "+0"),
    ("311.50", "+312", "+312"),
    ("-311.50", "-312", "-312"),
    ("123456", "+123456", "+1E+5"),
    ("12345678901234567890", "+1E+19", "+1E+19"),
])
@pytest.mark.parametrize("complete", [True, False])
def test_weekly_ledger_dividends_follow_total_without_widening_table(
    dividends, wide, narrow, complete,
):
    payload = {
        "base_currency": "PLN", "weeks": [],
        "active_portfolio_total": {
            "start": "2016-01-02", "complete": complete,
            "price_effect": "0", "total_change": "0", "fx_by_currency": {},
        },
    }
    original = _format_weekly_results_report(payload).splitlines()
    payload["active_portfolio_total"]["dividends_net_base"] = dividends

    lines = _format_weekly_results_report(payload).splitlines()

    assert lines[:7] == original[:7]
    assert lines[7].split()[:2] == ["DIV", "netto"]
    assert lines[7].split()[2:] == [wide if complete else narrow]
    assert len(lines[7]) == len(lines[6]) == len(lines[5])
    assert lines[8:] == original[7:]


def test_yearly_performance_report_is_one_table_with_all_totals():
    payload = {
        "base_currency": "PLN",
        "annual": [
            {
                "label": "2026 YTD", "value_end": "120000", "deposits": "100050",
                "withdrawals": "20020", "net_result": "7", "fees": "12", "xirr": "0.1",
                "realized_income": "3000", "tax_due": "1000", "complete": True,
            },
            {
                "label": "2025", "value_end": "110000", "deposits": "50000",
                "withdrawals": "10000", "net_result": "8", "fees": "6", "xirr": "0.2",
                "realized_income": "4000", "tax_due": "2000", "complete": True,
            },
        ],
        "overall": {"xirr": "0.15", "fees": "18"},
    }

    answer = _format_portfolio_performance_report(payload, "results-yearly")
    lines = answer.splitlines()

    assert lines[1].split() == [
        "Rok", "Portf", "Wpł", "Wypł", "Wynik", "XIRR", "Doch", "PIT",
    ]
    assert lines[3].split() == ["ALL", "120k", "150k", "30k", "0", "15,0%", "7k", "3k"]
    assert set(lines[4].replace(" ", "")) == {"-"}
    assert lines[5].split() == ["2026", "120k", "100k", "20k", "0", "10,0%", "3k", "1k"]
    assert lines[6].split() == ["2025", "110k", "50k", "10k", "0", "20,0%", "4k", "2k"]
    assert lines[7] == "Koszty łącznie: 18 PLN"
    assert "Zapł./poz." not in answer


def test_yearly_compact_amount_distinguishes_zero_from_rounding_to_zero():
    assert _performance_compact_amount(None) == "—"
    assert _performance_compact_amount("0") == "—"
    assert _performance_compact_amount("499") == "0"
    assert _performance_compact_amount("500") == "1k"


@pytest.mark.parametrize("text", [
    "jaki wpływ fx ma na ceny?", "nie podaj mi wpływ fx",
    "podaj mi wpływ fx i usuń portfel", "daj mi raport ekspozycji na waluty i dodaj PKO",
])
def test_report_recognition_does_not_swallow_other_intents(text):
    assert _currency_report_intent(text) is None


def test_fx_values_preserve_decimal_precision_and_negative_effects():
    payload = report()
    payload["total"] = {
        "value_start": "9007199254740993.01", "value_end": "9007199254740992.00",
        "price_effect": "0", "fx_effect": "-1.01", "total_change": "-1.01",
    }
    answer = _format_currency_report(payload, "fx")
    assert "Suma: 9 007 199 254 740 993,01 → 9 007 199 254 740 992,00 PLN" in answer
    assert "Suma                    -1,01      +0,00      -1,01" in answer


def test_fx_report_is_compact_sorted_and_uses_fixed_name_width():
    payload = report()
    numbers = payload["positions"][0]
    payload["positions"] = [
        {**numbers, "symbol": "AAA", "name": "Xtrackers MSCI World UCITS ETF Acc", "asset_type": "ETF", "currency": "EUR"},
        {**numbers, "symbol": "BBB", "name": "State Street MSCI Europe Small Cap UCITS ETF", "asset_type": "ETF", "currency": "EUR"},
        {**numbers, "symbol": "CCC", "name": "UBS Core MSCI World ETF", "asset_type": "ETF", "currency": "EUR"},
        {**numbers, "symbol": "DDD", "name": "Nikkei 225 UCITS ETF", "asset_type": "ETF", "currency": "JPY"},
        {**numbers, "symbol": "PZU.WA", "name": "Powszechny Zakład Ubezpieczeń SA", "asset_type": "STOCK", "currency": "PLN"},
        {**numbers, "symbol": "FFF", "name": "BETA WIG20TR Portfelowy FIZ", "asset_type": "ETF", "currency": "PLN"},
    ]
    payload["by_currency"] = [
        {"currency": currency, **payload["total"]}
        for currency in ("PLN", "JPY", "EUR")
    ]

    answer = _format_currency_report(payload, "fx")

    assert answer.index("\nEUR ") < answer.index("\nJPY ") < answer.index("\nPLN ")
    assert "World" in answer and "Xtrackers" not in answer
    assert "MSCI" not in answer and "State Street" not in answer and "UBS" not in answer
    assert "Europe Small Cap" in answer and "Core World" in answer
    assert "WIG20TR Portfelowy" in answer and "BETA" not in answer
    assert "PZU.WA" in answer and "Powszechny Zakład" not in answer
    assert all(symbol not in answer for symbol in ("AAA", "BBB", "CCC", "DDD", "FFF"))
    assert "\nEUR                   +620,00    +400,00    +220,00\n------------------ ---------- ---------- ----------\n" in answer
    rows = [line for line in answer.splitlines() if line.startswith(("Europe", "Core", "World", "Nikkei", "WIG20TR", "PZU.WA"))]
    assert all(len(line) == 51 for line in rows)


def test_fx_report_separates_table_and_currency_blocks_without_changing_values():
    payload = report()
    payload["auto_added_fx_pairs"] = []
    numbers = {
        "status": "priced", "total_change": "-38.49",
        "price_effect": "-40.50", "fx_effect": "2.01",
    }
    payload["positions"] = [
        {**numbers, "symbol": currency, "currency": currency}
        for currency in ("PLN", "JPY", "GBP", "EUR")
    ]
    payload["by_currency"] = [
        {**numbers, "currency": currency}
        for currency in ("PLN", "JPY", "GBP", "EUR")
    ]

    answer = _format_currency_report(payload, "fx")

    assert answer == "\n".join([
        "Wpływ FX · PLN",
        "",
        "Okres: 01.10.2026 → 26.10.2026",
        "",
        "Suma: 4 000,00 → 4 620,00 PLN",
        "",
        "Nazwa                       Δ          C         FX",
        "Suma                  +620,00    +400,00    +220,00",
        "------------------ ---------- ---------- ----------",
        "EUR                    -38,49     -40,50      +2,01",
        "GBP                    -38,49     -40,50      +2,01",
        "JPY                    -38,49     -40,50      +2,01",
        "PLN                    -38,49     -40,50      +2,01",
        "",
        "Nazwa                       Δ          C         FX",
        "------------------ ---------- ---------- ----------",
        "EUR                    -38,49     -40,50      +2,01",
        "------------------ ---------- ---------- ----------",
        "EUR                    -38,49     -40,50      +2,01",
        "",
        "GBP                    -38,49     -40,50      +2,01",
        "------------------ ---------- ---------- ----------",
        "GBP                    -38,49     -40,50      +2,01",
        "",
        "JPY                    -38,49     -40,50      +2,01",
        "------------------ ---------- ---------- ----------",
        "JPY                    -38,49     -40,50      +2,01",
        "",
        "PLN                    -38,49     -40,50      +2,01",
        "------------------ ---------- ---------- ----------",
        "PLN                    -38,49     -40,50      +2,01",
    ])


@pytest.mark.parametrize("field,column", [
    ("total_change", 0), ("price_effect", 1), ("fx_effect", 2),
])
@pytest.mark.parametrize("amount,formatted", [
    ("123.45", "123,45"),
    ("123456789012345.67", "123 456 789 012 345,67"),
])
def test_fx_columns_align_for_all_rows_without_losing_values(field, column, amount, formatted):
    payload = report()
    payload["auto_added_fx_pairs"] = []
    values = {"total_change": "0", "price_effect": "-2.01", "fx_effect": "3.02"}
    values[field] = amount
    payload["total"].update(values)
    payload["by_currency"][0].update(values)
    payload["positions"] = [
        {"symbol": "A", "currency": "EUR", "status": "priced", **values},
        {"symbol": "B", "currency": "EUR", "status": "priced", **{**values, field: "-" + amount}},
        {"symbol": "C" * 20, "currency": "EUR", "asset_type": "STOCK", "status": "unpriced"},
    ]
    original = deepcopy(payload)
    widths = [18, 10, 10, 10]
    widths[column + 1] = max(10, len(formatted) + 1)

    table = [
        line for line in _format_currency_report(payload, "fx").splitlines()[6:]
        if line
    ]
    cells = []
    for line in table:
        assert len(line) == sum(widths) + 3
        start = 0
        row = []
        for index, width in enumerate(widths):
            cell = line[start:start + width]
            row.append(cell.strip())
            assert cell == (cell.strip().ljust(width) if index == 0 else cell.strip().rjust(width))
            start += width
            if index < 3:
                assert line[start] == " "
                start += 1
        cells.append(row)

    assert cells[0] == ["Nazwa", "Δ", "C", "FX"]
    assert cells[2] == ["-" * width for width in widths]
    data = [row for row in cells if row[0] not in ("Nazwa", "-" * 18)]
    assert [row[0] for row in data] == ["Suma", "EUR", "EUR", "A", "B", "C" * 17 + "…"]
    expected = ["+0,00", "-2,01", "+3,02"]
    expected[column] = "+" + formatted
    assert all(row[1:] == expected for row in data[:4])
    assert data[4][1:] == [*expected[:column], "-" + formatted, *expected[column + 1:]]
    assert data[5][1:] == ["—", "—", "—"]
    assert payload == original


def test_fx_report_separators_preserve_telegram_html_escaping():
    payload = report()
    payload["positions"][0]["name"] = "A&B <C>_D* [E]"
    telegram = FakeTelegram()

    handle_message(telegram_message("/fx"), 42, ReportBackend(payload), telegram)

    assert "Odświeżam ceny przed raportem FX" in telegram.messages[0][1]
    answer = telegram.messages[-1][1]
    assert telegram.parse_modes[-1] == "HTML"
    assert answer.startswith("<pre>") and answer.endswith("</pre>")
    assert "A&amp;B &lt;C&gt;_D* [E]" in answer
    assert answer.count("------------------ ---------- ---------- ----------") == 3
    assert unescape(answer.removeprefix("<pre>").removesuffix("</pre>")) == (
        _format_currency_report(payload, "fx")
    )


def test_fx_header_prefers_report_period_over_unrelated_daily_change():
    payload = report()
    payload["daily_fx_rates"] = [
        {"pair": "USD/PLN", "latest_rate": "4.001", "change_percent": "0.025"},
    ]
    payload["period_fx_rates"] = [
        {"pair": "USD/PLN", "start_rate": "4.001", "end_rate": "4.001",
         "change_percent": "0"},
        {"pair": "EUR/PLN", "start_rate": "4", "end_rate": "4.001",
         "change_percent": "0.025"},
        {"pair": "JPY/PLN", "start_rate": None, "end_rate": "0.025",
         "change_percent": None},
    ]

    answer = _format_currency_report(payload, "fx")

    section = answer.split("Kursy FX — zmiana w okresie raportu\n")[1].split("\n\n")[0]
    lines = section.splitlines()
    assert lines[0].split() == ["Para", "Kurs", "od", "Kurs", "do", "Zmiana", "%"]
    assert lines[1].split() == ["USD/PLN", "4,001", "4,001", "+0,00%"]
    assert lines[2].split() == ["EUR/PLN", "4", "4,001", "+0,02%"]
    assert lines[3].split() == ["JPY/PLN", "brak", "danych", "0,025", "brak", "danych"]
    assert "poprzedniego dnia" not in answer


def test_empty_period_fx_does_not_fall_back_to_daily_change():
    payload = report()
    payload["daily_fx_rates"] = [
        {"pair": "USD/PLN", "latest_rate": "4", "change_percent": "1"},
    ]
    payload["period_fx_rates"] = []

    assert "Kursy FX" not in _format_currency_report(payload, "fx")


def test_daily_fx_section_contains_only_rates_and_signed_percentages():
    payload = report()
    payload["daily_fx_rates"] = [
        {"pair": "EUR/PLN", "latest_rate": "4.12345678", "change_percent": "1.25"},
        {"pair": "USD/PLN", "latest_rate": "3.9", "change_percent": "-2.5"},
        {"pair": "JPY/PLN", "latest_rate": "0.025", "change_percent": "0"},
        {"pair": "GBP/PLN", "latest_rate": "5", "change_percent": None},
        {"pair": "CHF/PLN", "latest_rate": None, "change_percent": None},
    ]
    original = deepcopy(payload)

    answer = _format_currency_report(payload, "fx")

    summary, remainder = answer.split("Kursy FX — zmiana względem poprzedniego dnia\n")
    section, impact = remainder.split("\n\n", 1)
    assert "Suma: 4 000,00 → 4 620,00 PLN" in summary
    assert impact.startswith("Nazwa")
    lines = section.splitlines()
    assert lines[0].split() == ["Para", "Ostatni", "kurs", "Zmiana", "%", "(1d)"]
    assert lines[1].split() == ["EUR/PLN", "4,12345678", "+1,25%"]
    assert lines[2].split() == ["USD/PLN", "3,9", "-2,50%"]
    assert lines[3].split() == ["JPY/PLN", "0,025", "+0,00%"]
    assert lines[4].split() == ["GBP/PLN", "5", "brak", "danych"]
    assert lines[5].split() == ["CHF/PLN", "brak", "danych", "brak", "danych"]
    assert len({len(line) for line in lines}) == 1
    assert all(column not in section for column in ("Δ", " C ", "efekt"))
    assert payload == original
    del payload["daily_fx_rates"]
    assert summary + impact == _format_currency_report(payload, "fx")


@pytest.mark.parametrize("latest", [None, "0", "-1", "NaN", "Infinity", "invalid"])
def test_daily_fx_unavailable_values_are_explicit(latest):
    payload = report()
    payload["daily_fx_rates"] = [
        {"pair": "USD/PLN", "latest_rate": latest, "change_percent": None},
    ]
    section = _format_currency_report(payload, "fx").split("Kursy FX", 1)[1].split("\n\n")[0]
    assert "brak danych" in section
    assert "0,00%" not in section


def test_daily_fx_rates_are_escaped_and_split_with_the_impact_report():
    payload = report()
    payload["daily_fx_rates"] = [
        {"pair": f"{index}<&😀>/PLN", "latest_rate": "4", "change_percent": "1"}
        for index in range(150)
    ]
    telegram = FakeTelegram()

    handle_message(telegram_message("/fx"), 42, ReportBackend(payload), telegram)

    assert "Odświeżam ceny przed raportem FX" in telegram.messages[0][1]
    chunks = [text for _, text in telegram.messages if text.startswith("<pre>")]
    assert len(chunks) > 1
    assert all(mode == "HTML" for mode in telegram.parse_modes if mode)
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 3900 for chunk in chunks)
    assert "&lt;&amp;😀&gt;" in chunks[0]
    assert "\n".join(
        unescape(chunk.removeprefix("<pre>").removesuffix("</pre>"))
        for chunk in chunks
    ) == _format_currency_report(payload, "fx")


def test_exposure_shares_are_percentages_not_monetary_values():
    payload = report("exposure")
    payload["by_currency"][0]["share"] = "0.625"
    answer = _format_currency_report(payload, "exposure")
    assert "62,50%" in answer
    assert "Suma: 4 620,00 PLN" in answer
    assert "Wartość" in answer and "Udział" in answer
    assert "Vanguard & Global" in answer
    assert "VWCE" not in answer


def test_exposure_report_uses_fx_style_names_and_table_layout():
    payload = report("exposure")
    payload["auto_added_fx_pairs"] = []
    payload["positions"] = [
        {
            "symbol": "VWCE", "name": "Vanguard FTSE All-World UCITS ETF Acc",
            "status": "priced", "currency": "EUR", "value": "3000",
        },
        {
            "symbol": "CSPX", "name": "iShares Core S&P 500 UCITS ETF",
            "status": "priced", "currency": "USD", "value": "1620",
        },
        {
            "symbol": "PKO", "name": "Powszechny Zakład", "asset_type": "STOCK",
            "status": "priced", "currency": "PLN", "value": "0",
        },
    ]
    payload["by_currency"] = [
        {"currency": "EUR", "value": "3000", "share": "0.649350649"},
        {"currency": "USD", "value": "1620", "share": "0.350649351"},
        {"currency": "PLN", "value": "0", "share": "0"},
    ]
    payload["total"] = {"value": "4620"}

    answer = _format_currency_report(payload, "exposure")

    assert answer.splitlines()[:7] == [
        "Ekspozycja · PLN",
        "",
        "26.10.2026",
        "",
        "Suma: 4 620,00 PLN",
        "Wynik: brak danych",
        "",
    ]
    assert "Nazwa" in answer and "Wartość" in answer and "Udział" in answer
    assert "Vanguard FTSE All…" in answer
    assert "Core S&P 500" in answer
    assert "iShares" not in answer and "UCITS" not in answer and "ETF" not in answer
    assert "PKO" in answer and "Powszechny" not in answer
    assert "VWCE" not in answer and "CSPX" not in answer
    assert answer.index("\nEUR ") < answer.index("\nUSD ") < answer.index("\nPLN ")


def test_exposure_report_shows_portfolio_result_absolute_and_percent():
    payload = report("exposure")
    payload["auto_added_fx_pairs"] = []
    payload["positions"] = [{
        "symbol": "VWCE", "name": "Vanguard Global", "status": "priced",
        "currency": "EUR", "value": "4620", "value_start": "4000", "total_change": "620",
    }]
    payload["by_currency"] = [{"currency": "EUR", "value": "4620", "share": "1"}]
    payload["total"] = {"value": "4620", "value_start": "4000", "total_change": "620"}

    answer = _format_currency_report(payload, "exposure")

    assert "26.10.2026" in answer
    assert "Okres:" not in answer
    assert "Wynik: +620,00 PLN (+15,50%)" in answer


@pytest.mark.parametrize("kind", ["fx", "exposure"])
def test_partial_reports_warn_without_rendering_unpriced_values_as_zero(kind):
    payload = report(kind)
    payload["positions"].append({
        "symbol": "MISSING", "currency": "USD", "status": "unpriced",
        "fallback_used": False, "value": None, "fx_effect": None,
    })
    payload["missing_fx_pairs"] = ["USD/PLN"]
    payload["unpriced_reasons"] = [{"symbol": "MISSING", "reasons": ["missing_price", "missing_fx"]}]
    answer = _format_currency_report(payload, kind)
    assert "Raport niepełny" in answer
    assert "MISSING (USD): missing_price, missing_fx" in answer
    assert "Brakujące kursy FX: USD/PLN" in answer
    assert "MISSING" in answer
    assert "Suma:" in answer
    if kind == "exposure":
        assert "—" in answer


@pytest.mark.parametrize("kind", ["fx", "exposure"])
def test_empty_reports_allow_null_periods_and_totals(kind):
    payload = {
        "base_currency": "PLN", "period": {"from": None, "to": None},
        "positions": [], "by_currency": [], "total": None,
        "missing_fx_pairs": [], "auto_added_fx_pairs": [], "unpriced_reasons": [],
    }
    answer = _format_currency_report(payload, kind)
    if kind == "fx":
        assert "Okres: brak danych → brak danych" in answer
    else:
        assert "Ekspozycja · PLN\n\nbrak danych\n\nBrak pozycji w raporcie." == answer
        assert "Okres:" not in answer
    assert "Brak pozycji w raporcie." in answer
    assert "0,00" not in answer


@pytest.mark.parametrize("kind", ["fx", "exposure"])
def test_long_reports_are_split_without_losing_positions_or_warnings(kind):
    payload = report(kind)
    payload["positions"] *= 100
    payload["positions"][0]["symbol"] = "DEMO<&😀>"
    payload["missing_fx_pairs"] = ["USD/PLN"]
    backend, telegram = ReportBackend(payload), FakeTelegram()
    handle_message(telegram_message(f"/{kind}"), 42, backend, telegram)
    if kind == "fx":
        assert "Odświeżam ceny przed raportem FX" in telegram.messages[0][1]
    chunks = [text for _, text in telegram.messages if text.startswith("<pre>")]
    assert len(chunks) > 1
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 3900 for chunk in chunks)
    assert all(mode == "HTML" for mode in telegram.parse_modes if mode)
    plain_chunks = [unescape(chunk.removeprefix("<pre>").removesuffix("</pre>")) for chunk in chunks]
    assert "\n".join(plain_chunks) == _format_currency_report(payload, kind)
    assert "Brakujące kursy FX: USD/PLN" in "\n".join(plain_chunks)


@pytest.mark.parametrize("text", ["/fx", "podaj mi wpływ fx", "/exposure"])
@pytest.mark.parametrize("user_id,chat_type", [(7, "private"), (42, "group")])
def test_report_access_is_checked_before_backend_calls(text, user_id, chat_type):
    backend, telegram = ReportBackend(), FakeTelegram()
    handle_message(telegram_message(text, user_id=user_id, chat_type=chat_type), 42, backend, telegram)
    assert not backend.calls
    assert len(telegram.messages) == 1


@pytest.mark.parametrize("command", ["/fx", "/exposure"])
def test_report_commands_reject_unsupported_arguments(command):
    backend, telegram = ReportBackend(), FakeTelegram()
    handle_message(telegram_message(f"{command} ignored"), 42, backend, telegram)
    assert not backend.calls
    assert telegram.messages == [(100, f"Użycie: {command} (bez argumentów).")]


@pytest.mark.parametrize("command", ["/fx", "/exposure"])
def test_report_backend_errors_are_reported_without_llm_fallback(command):
    backend, telegram = ReportBackend(error=BackendError("fixture unavailable", 503)), FakeTelegram()
    handle_message(telegram_message(command), 42, backend, telegram)
    assert backend.calls == (
        ["refresh_now", "fx"] if command == "/fx" else ["exposure"]
    )
    assert telegram.messages[-1] == (100, "Błąd backendu: fixture unavailable")


def test_fx_refresh_failure_still_renders_stored_report():
    backend = ReportBackend(refresh_error=BackendError("refresh busy", 409))
    telegram = FakeTelegram()
    handle_message(telegram_message("/fx"), 42, backend, telegram)
    assert backend.calls == ["refresh_now", "fx"]
    assert "Nie udało się odświeżyć cen" in telegram.messages[1][1]
    assert "Wpływ FX" in telegram.messages[-1][1]


@pytest.mark.parametrize("method,path,kind", [
    ("fx_impact", "/portfolio-ledger/fx-impact", "fx"),
    ("currency_exposure", "/portfolio-ledger/currency-exposure", "exposure"),
    ("weekly_ledger_results", "/portfolio-ledger/results", "ledger-results"),
    ("portfolio_performance", "/portfolio-ledger/performance", "performance"),
])
def test_backend_report_methods_use_existing_get_client(method, path, kind):
    payload = (
        results_report() if kind in {"results", "ledger-results"}
        else {"rolling_365_days": {}, "annual": []} if kind == "performance"
        else report(kind)
    )

    def respond(request):
        assert request.method == "GET"
        assert request.url.path == path
        return httpx.Response(200, json=payload)

    with httpx.Client(base_url="http://backend", transport=httpx.MockTransport(respond)) as client:
        backend = BackendClient("http://backend", client)
        assert getattr(backend, method)() == payload


def test_report_preserves_pending_write_confirmation():
    confirmations = Confirmations()
    pending = confirmations.propose("watch", "PKO", 42, 100)
    handle_message(telegram_message("/fx"), 42, ReportBackend(), FakeTelegram(), confirmations)
    assert confirmations.pending is pending


def test_report_commands_are_discoverable():
    telegram = FakeTelegram()
    handle_message(telegram_message("/start"), 42, ReportBackend(), telegram)
    commands = telegram.messages[0][1].split("Komendy:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert "/fx" in commands
    assert "/exposure" in commands
    assert "/results" not in commands
    assert "/results_ledger" in commands
    assert "/results_365" in telegram.messages[0][1]
    assert "/results_yearly" in telegram.messages[0][1]
    assert "/results-ledger" not in telegram.messages[0][1]
    assert "/results-365" not in telegram.messages[0][1]
    assert "/results-yearly" not in telegram.messages[0][1]
