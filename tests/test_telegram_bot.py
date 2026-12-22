import logging
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from models import Instrument, PriceHistory, WatchedInstrument
from main import app
from prices.service import get_price_provider
from services.llm import GeminiAPIWebSearchEngine, OllamaLLMService
from services.error_handling import RetryPolicy
from services.llm.base import ServiceError, ServiceTimeoutError
from services.telegram_actions import (
    Action, ActionPlan, Clarification, IntentParser, deterministic_plan, prepare_plan,
)
from schemas import LedgerTradeCreate
from services.xtb_import import XtbImportBatch
from telegram_bot import (
    BOT_COMMANDS, BackendClient, BackendError, Confirmations, Settings, TelegramApiError,
    TelegramClient,
    _ask_question, _format_list, _format_price, handle_callback, handle_message, main,
    run_polling,
)


class FakeBackend:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def health(self):
        self.calls.append("health")
        if self.error:
            raise self.error
        return "Backend działa."

    def portfolio(self):
        self.calls.append("portfolio")
        if self.error:
            raise self.error
        return self.response or {
            "total": 1,
            "items": [
                {
                    "symbol": "VWCE",
                    "quantity": "10.0000",
                    "cost_basis_base": "4320.00",
                    "currency": "EUR",
                    "broker": "MBANK",
                    "account_type": "STANDARD",
                }
            ],
        }

    def watchlist(self):
        self.calls.append("watchlist")
        if self.error:
            raise self.error
        return self.response or {"total": 1, "items": [{"symbol": "VWCE"}]}

    def prices(self, symbol):
        return {"latest": None}

    def instruments(self):
        self.calls.append("instruments")
        if self.error:
            raise self.error
        return {"total": 0, "items": []}

    def refresh_now(self):
        self.calls.append("refresh_now")
        if self.error:
            raise self.error
        return {"refreshed": [], "failed": []}

    def weekly_results(self):
        self.calls.append("weekly_results")
        if self.error:
            raise self.error
        return {
            "base_currency": "PLN",
            "notowanie": None,
            "weeks": [],
            "missing_fx_pairs": [],
            "auto_added_fx_pairs": [],
        }

    def weekly_ledger_results(self):
        self.calls.append("weekly_ledger_results")
        if self.error:
            raise self.error
        return {
            "base_currency": "PLN",
            "notowanie": None,
            "weeks": [],
            "missing_fx_pairs": [],
            "auto_added_fx_pairs": [],
        }

    def preview_xtb_import(self, events):
        self.calls.append(("preview_xtb_import", events))
        return {
            "new_events": 2, "already_imported": 1, "matched_manual": 1,
            "committed": False,
        }

    def commit_xtb_import(self, events):
        self.calls.append(("commit_xtb_import", events))
        return {
            "new_events": 2, "already_imported": 1, "matched_manual": 1,
            "committed": True,
        }

    def prepare_action_plan(self, plan):
        catalog = [{"symbol": action.instrument_query.upper()} for action in plan.actions]
        return prepare_plan(plan, catalog, self.watchlist()["items"], [])

    def execute_action_plan(self, plan):
        for action in plan.actions:
            self.mutate_watchlist("watch", action.symbol)

    def mutate_watchlist(self, action, symbol):
        self.calls.append((action, symbol))
        if self.error:
            raise self.error


class FakeTelegram:
    def __init__(self):
        self.messages = []
        self.markups = []
        self.callbacks = []
        self.parse_modes = []
        self.command_menu = None
        self.command_menu_error = None
        self.downloads = []
        self.document_content = b""

    def send_message(self, chat_id, text, reply_markup=None, *, parse_mode=None):
        self.messages.append((chat_id, text))
        self.markups.append(reply_markup)
        self.parse_modes.append(parse_mode)

    def answer_callback(self, callback_id, text):
        self.callbacks.append((callback_id, text))

    def set_commands(self):
        if self.command_menu_error:
            raise self.command_menu_error
        self.command_menu = BOT_COMMANDS

    def download_document(self, file_id):
        self.downloads.append(file_id)
        return self.document_content


def telegram_message(text="/start", user_id=42, chat_type="private"):
    return {
        "from": {"id": user_id},
        "chat": {"id": 100, "type": chat_type},
        "text": text,
    }


def mapped_intent_parser(mapped_method, args=None, **overrides):
    payload = {
        "intent": "ask" if mapped_method == "ask.query" else "read",
        "method": mapped_method, "args": args or {}, "confidence": 0.99,
        "requires_confirmation": True, "missing_fields": [], **overrides,
    }
    return IntentParser(SimpleNamespace(format_response=lambda *_: json.dumps(payload)))


@pytest.mark.parametrize("text,yesterday", [
    ("/refresh_prices@eclipsis", False),
    ("/refresh_prices_yesterday", True),
    ("odśwież ceny", False),
    ("wymuś refresh cen", False),
    ("pobierz ceny za wczoraj", True),
    ("uzupełnij wczorajsze ceny", True),
])
def test_price_refresh_telegram_to_service_and_database(client, db, monkeypatch, text, yesterday):
    from sqlalchemy import select
    from test_prices import make_provider

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 3, 0, 1, tzinfo=timezone.utc)

    monkeypatch.setattr("prices.service.datetime", Clock)
    monkeypatch.setattr("prices.service.warsaw_today", lambda: datetime(2026, 10, 3).date())
    day = datetime(2026, 10, 2).date()
    calls = []
    provider = make_provider({"CDR": {
        "symbol": "CDR", "close": "150.50", "currency": "PLN", "datetime": day.isoformat(),
        "meta": {"symbol": "CDR", "currency": "PLN"},
        "values": [{"datetime": day.isoformat(), "close": "150.50"}],
    }}, calls)
    app.dependency_overrides[get_price_provider] = lambda: provider
    db.add(WatchedInstrument(symbol="CDR"))
    db.commit()
    telegram = FakeTelegram()

    handle_message(
        telegram_message(text), 42, BackendClient("http://testserver", client=client),
        telegram, intent_parser=IntentParser(),
    )

    assert len(calls) == 1
    assert calls[0].url.path == ("/time_series" if yesterday else "/quote")
    if yesterday:
        assert calls[0].url.params["start_date"] == day.isoformat()
    stored = db.scalar(select(PriceHistory).where(PriceHistory.symbol == "CDR"))
    assert stored is not None
    assert stored.trading_date == day
    answer = telegram.messages[-1][1]
    assert "Zapisano: 1; braki/błędy: 0" in answer
    assert ("za wczoraj (CET)" if yesterday else "teraz") in answer
    assert all(markup is None for markup in telegram.markups)


@pytest.mark.parametrize("method,command", [
    ("prices.refresh_now", "/refresh_prices"),
    ("prices.refresh_yesterday", "/refresh_prices_yesterday"),
])
def test_price_refresh_llm_decision_uses_same_handler(client, method, command):
    backend = BackendClient("http://testserver", client=client)
    natural, slash = FakeTelegram(), FakeTelegram()
    handle_message(
        telegram_message("Wykonaj kolekcję notowań"), 42, backend, natural,
        intent_parser=mapped_intent_parser(method),
    )
    handle_message(telegram_message(command), 42, backend, slash)
    assert natural.messages == slash.messages
    assert "Dostawcy cen są niedostępni" in slash.messages[-1][1]


@pytest.mark.parametrize("text", [
    "/refresh_prices", "/refresh_prices_yesterday", "odśwież ceny", "pobierz ceny za wczoraj",
])
@pytest.mark.parametrize("user_id,chat_type", [(7, "private"), (42, "group")])
def test_price_refresh_rejects_unauthorized_requests(text, user_id, chat_type):
    handle_message(
        telegram_message(text, user_id=user_id, chat_type=chat_type),
        42, object(), FakeTelegram(), intent_parser=IntentParser(),
    )


@pytest.mark.parametrize("command", ["/refresh_prices", "/refresh_prices_yesterday"])
def test_price_refresh_rejects_arguments_without_backend_call(command):
    telegram = FakeTelegram()
    handle_message(telegram_message(command + " AAPL"), 42, object(), telegram)
    assert "bez argumentów" in telegram.messages[-1][1]


@pytest.mark.parametrize("status,expected", [
    (409, "Odświeżanie cen już trwa"),
    (503, "Dostawcy cen są niedostępni"),
    (500, "Wynik odświeżenia może być częściowy lub nieznany"),
])
@pytest.mark.parametrize("method", ["refresh_now", "refresh_yesterday"])
def test_backend_price_refresh_reports_failures_without_retries(status, expected, method):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, json={"detail": "upstream internal details"})

    backend = BackendClient("", client=httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(handle),
    ))
    with pytest.raises(BackendError, match=expected):
        getattr(backend, method)()
    assert len(calls) == 1


@pytest.mark.parametrize("payload", [{}, [], {"failed": []}])
def test_backend_price_refresh_rejects_invalid_summary(payload):
    backend = BackendClient("", client=httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=payload),
        ),
    ))
    with pytest.raises(BackendError, match="nieprawidłowe podsumowanie"):
        backend.refresh_now()


@pytest.mark.parametrize("requested,refreshed,failed,expected", [
    ([], [], [], "Brak śledzonych instrumentów"),
    (["CDR"], [], [{"symbol": "CDR", "reason": "missing"}], "Nie pobrano: CDR"),
])
def test_price_refresh_reports_empty_portfolio_or_missing_quotes(requested, refreshed, failed, expected):
    backend = SimpleNamespace(refresh_yesterday=lambda: {
        "requested": requested, "refreshed": refreshed, "failed": failed,
    })
    telegram = FakeTelegram()
    handle_message(telegram_message("/refresh_prices_yesterday"), 42, backend, telegram)
    assert expected in telegram.messages[-1][1]
    assert "Zapisano: 0" in telegram.messages[-1][1]


@pytest.mark.parametrize("method,command,args", [
    ("quota.get", "/quota", {}),
    ("portfolio.list", "/portfolio", {}),
    ("watchlist.list", "/watchlist", {}),
    ("fx.impact", "/fx", {}),
    ("currency.exposure", "/exposure", {}),
    ("portfolio.results", "/results-ledger", {}),
    ("daily.run", "/daily", {}),
    ("daily.run", "/daily portfolio", {"selection": "portfolio"}),
    ("daily.run", "/daily watchlist", {"selection": "watchlist"}),
    ("daily.run", "/daily VWCE", {"selection": "VWCE"}),
])
def test_unmatched_read_nl_uses_slash_response_without_confirmation(monkeypatch, method, command, args):
    backend = FakeBackend()

    def report(kind):
        backend.calls.append(kind)
        return {"base_currency": "PLN", "total": {"value": "4620", "fx_effect": "220"}}

    backend.fx_impact = lambda: report("fx")
    backend.currency_exposure = lambda: report("exposure")
    daily_selections = []

    def daily(send, *, selection):
        daily_selections.append(selection)
        send(f"<b>Briefing {selection}</b>")

    monkeypatch.setattr("telegram_bot._run_daily_briefing", daily)
    monkeypatch.setattr("telegram_bot._quota_status", lambda _: "Status limitów: 12")
    natural, slash = FakeTelegram(), FakeTelegram()
    # Read routing must work even when the confirmation store is unavailable.
    handle_message(
        telegram_message("Przedstaw mi aktualny stan finansów"), 42, backend, natural,
        intent_parser=mapped_intent_parser(method, args),
    )
    calls = list(backend.calls)
    backend.calls.clear()
    handle_message(telegram_message(command), 42, backend, slash)
    assert natural.messages == slash.messages
    assert natural.parse_modes == slash.parse_modes
    assert natural.messages
    assert all(markup is None for markup in natural.markups)
    assert backend.calls == calls
    if method == "daily.run":
        assert daily_selections == [args.get("selection")] * 2


@pytest.mark.parametrize("overrides,expected", [
    ({"confidence": 0.4}, "pewien"),
    ({"missing_fields": ["args.selection"]}, "Brakuje"),
    ({"intent": "clarify", "method": "clarify.request",
      "args": {"question": "Czy chodzi o listę portfela czy ekspozycję?"}}, "Czy chodzi"),
])
def test_nl_clarification_does_not_execute_or_confirm(overrides, expected):
    backend, telegram, confirmations = FakeBackend(), FakeTelegram(), Confirmations()
    handle_message(
        telegram_message("Niejasne polecenie"), 42, backend, telegram, confirmations,
        intent_parser=mapped_intent_parser("portfolio.list", **overrides),
    )
    assert backend.calls == []
    assert confirmations.pending is None
    assert telegram.markups == [None]
    assert expected in telegram.messages[-1][1]


def test_nl_read_uses_existing_backend_error_handling():
    telegram = FakeTelegram()
    handle_message(
        telegram_message("Przedstaw moje inwestycje"), 42,
        FakeBackend(error=BackendError("HTTP 503", 503)), telegram,
        intent_parser=mapped_intent_parser("portfolio.list"),
    )
    assert telegram.messages == [(100, "Błąd backendu: HTTP 503")]


def test_unauthorized_user_is_rejected_without_backend_call():
    backend = FakeBackend()
    telegram = FakeTelegram()

    handle_message(telegram_message("/portfolio", user_id=7), 42, backend, telegram)

    assert telegram.messages == [(100, "Brak autoryzacji.")]
    assert backend.calls == []


def test_daily_command_runs_once_and_sends_each_instrument_separately(monkeypatch):
    calls = []

    def daily(send, *, selection):
        assert selection is None
        calls.append("daily")
        send("<b>AAA</b> research")
        send("<b>BBB</b> research")

    def quota(reader):
        calls.append("quota")
        return "QUOTA after daily"

    monkeypatch.setattr("telegram_bot._run_daily_briefing", daily)
    monkeypatch.setattr("telegram_bot._quota_status", quota)
    telegram, backend = FakeTelegram(), FakeBackend()
    handle_message(telegram_message("/daily@eclipsis"), 42, backend, telegram, quota_reader=object())
    assert calls == ["daily", "quota"]
    assert len(telegram.messages) == 4
    assert telegram.messages[1:] == [
        (100, "<b>AAA</b> research"), (100, "<b>BBB</b> research"), (100, "QUOTA after daily"),
    ]
    assert telegram.parse_modes == [None, "HTML", "HTML", "HTML"]
    assert backend.calls == []


def test_weekly_command_runs_once_and_sends_each_instrument_separately(monkeypatch):
    calls = []

    def weekly(send, *, selection):
        assert selection is None
        calls.append("weekly")
        send("<b>AAA</b> weekly")
        send("<b>BBB</b> weekly")

    monkeypatch.setattr("telegram_bot._run_weekly_briefing", weekly)
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: calls.append("quota") or "QUOTA")
    telegram, backend = FakeTelegram(), FakeBackend()

    handle_message(telegram_message("/weekly@eclipsis"), 42, backend, telegram, quota_reader=object())

    assert calls == ["weekly", "quota"]
    assert telegram.messages == [
        (100, "Przygotowuje raport tygodniowy. Kazdy instrument otrzyma osobna wiadomosc."),
        (100, "<b>AAA</b> weekly"),
        (100, "<b>BBB</b> weekly"),
        (100, "QUOTA"),
    ]
    assert telegram.parse_modes == [None, "HTML", "HTML", "HTML"]
    assert backend.calls == []


def test_weekly_checks_access_before_running(monkeypatch):
    monkeypatch.setattr(
        "telegram_bot._run_weekly_briefing",
        lambda *args, **kwargs: pytest.fail("Unauthorized weekly must not start"),
    )
    telegram, backend = FakeTelegram(), FakeBackend()

    handle_message(telegram_message("/weekly", user_id=7), 42, backend, telegram)

    assert telegram.messages == [(100, "Brak autoryzacji.")]
    assert backend.calls == []


def test_weekly_failure_is_reported_without_retry(monkeypatch):
    calls = []

    def fail(send, *, selection):
        calls.append("weekly")
        raise ServiceError("fixture budget failure", "search_budget")

    monkeypatch.setattr("telegram_bot._run_weekly_briefing", fail)
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: "QUOTA")
    telegram = FakeTelegram()

    handle_message(
        telegram_message("/weekly"), 42, FakeBackend(), telegram,
        retry=RetryPolicy(max_attempts=3, backoff_seconds=0), quota_reader=object(),
    )

    assert calls == ["weekly"]
    assert len(telegram.messages) == 3
    assert "WeeklyBriefing" in telegram.messages[-2][1]
    assert telegram.messages[-1][1] == "QUOTA"


@pytest.mark.parametrize("text,user_id,chat_type", [
    ("/daily", 7, "private"), ("/daily", 42, "group"),
    ("/daily portfolio", 7, "private"), ("/daily AAA", 42, "group"),
])
def test_daily_checks_access_and_arguments_before_running(monkeypatch, text, user_id, chat_type):
    def never(send, **kwargs):
        pytest.fail("Daily must not start")

    monkeypatch.setattr("telegram_bot._run_daily_briefing", never)
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: pytest.fail("Quota must not run"))
    telegram, backend = FakeTelegram(), FakeBackend()
    handle_message(telegram_message(text, user_id=user_id, chat_type=chat_type), 42, backend, telegram)
    assert len(telegram.messages) == 1
    assert backend.calls == []


@pytest.mark.parametrize("text", ["/daily", "/daily portfolio", "/daily watchlist", "/daily AAA"])
@pytest.mark.parametrize("error", [
    ServiceError("fixture budget failure", "search_budget"),
    ValueError("Missing catalog instruments; use POST /instruments"),
    RuntimeError("fixture generation failure"),
])
def test_daily_failure_is_reported_without_retry(monkeypatch, text, error):
    calls = []

    def fail(send, *, selection):
        calls.append("daily")
        raise error

    monkeypatch.setattr("telegram_bot._run_daily_briefing", fail)
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: "QUOTA after failure")
    telegram = FakeTelegram()
    handle_message(telegram_message(text), 42, FakeBackend(), telegram,
                   retry=RetryPolicy(max_attempts=3, backoff_seconds=0), quota_reader=object())
    assert calls == ["daily"]
    assert len(telegram.messages) == 3
    assert "DailyBriefing" in telegram.messages[-2][1]
    assert telegram.messages[-1][1] == "QUOTA after failure"


def test_daily_splits_final_quota_without_truncating_or_html(monkeypatch):
    report = "QUOTA\n" + "x" * 8000 + "\nEND QUOTA"
    monkeypatch.setattr("telegram_bot._run_daily_briefing", lambda send, **kwargs: send("<b>AAA</b> research"))
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: report)
    telegram = FakeTelegram()
    handle_message(telegram_message("/daily"), 42, FakeBackend(), telegram, quota_reader=object())
    chunks = [text for _, text in telegram.messages[2:]]
    assert "".join(chunks) == report
    assert all(len(chunk) <= 3900 for chunk in chunks)
    assert all(mode is None for mode in telegram.parse_modes[2:])


def test_daily_is_listed_in_start_help():
    telegram = FakeTelegram()
    handle_message(telegram_message("/start"), 42, FakeBackend(), telegram)
    assert "/daily" in telegram.messages[0][1]
    assert "/weekly" in telegram.messages[0][1]
    assert (
        "Argumenty dla /daily i /weekly: portfolio, watchlist lub SYMBOL."
        in telegram.messages[0][1]
    )


@pytest.mark.parametrize("text", ["/daily portfolio AAA", "/daily AAA BBB"])
def test_daily_invalid_arguments_send_usage_then_quota_without_generation(monkeypatch, text):
    monkeypatch.setattr("telegram_bot._run_daily_briefing",
                        lambda *args, **kwargs: pytest.fail("Daily must not start"))
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: "QUOTA after usage")
    telegram = FakeTelegram()
    handle_message(telegram_message(text), 42, FakeBackend(), telegram, quota_reader=object())
    assert len(telegram.messages) == 2
    assert "/daily [portfolio|watchlist|SYMBOL]" in telegram.messages[0][1]
    assert telegram.messages[-1][1] == "QUOTA after usage"


@pytest.mark.parametrize("stage", ["start", "delivery", "error_report"])
def test_daily_attempts_quota_even_after_telegram_transport_error(monkeypatch, stage):
    calls = []

    class FailingTelegram(FakeTelegram):
        def send_message(self, chat_id, text, *args, **kwargs):
            calls.append(text)
            if (stage == "start" and len(calls) == 1
                    or stage == "delivery" and text == "Research"
                    or stage == "error_report" and "DailyBriefing" in text):
                raise TelegramApiError("fixture transport error")
            super().send_message(chat_id, text, *args, **kwargs)

    def daily(send, **kwargs):
        if stage == "error_report":
            raise ValueError("fixture generation error")
        send("Research")

    monkeypatch.setattr("telegram_bot._run_daily_briefing", daily)
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: "QUOTA after transport error")
    with pytest.raises(TelegramApiError):
        handle_message(telegram_message("/daily"), 42, FakeBackend(), FailingTelegram(),
                       quota_reader=object())
    assert calls[-1] == "QUOTA after transport error"
    assert calls.count("Research") <= 1


@pytest.mark.parametrize("command,symbols", [
    ("/daily", ["AAA", "BBB"]),
    ("/daily portfolio", ["AAA"]),
    ("/daily@eclipsis WATCHLIST", ["BBB"]),
    ("/daily bbb", ["BBB"]),
])
def test_daily_uses_real_runner_with_mocked_gemini_and_no_local_llm(
    monkeypatch, db, session_factory, command, symbols,
):
    from models import Briefing, Instrument, PortfolioLedgerEvent, WatchedInstrument
    from sqlalchemy import select

    db.add_all([
        Instrument(symbol="AAA", name="First", asset_type="STOCK", currency="PLN"),
        Instrument(symbol="BBB", name="Second", asset_type="ETF", currency="EUR"),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="AAA", broker="MBANK", account_type="STANDARD",
            quantity=1, unit_price=1, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 11, 10),
        ),
        WatchedInstrument(symbol="BBB"),
    ])
    db.commit()
    monkeypatch.setattr("models.SessionLocal", session_factory)
    monkeypatch.setattr("models.engine", session_factory.kw["bind"])
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "false")
    monkeypatch.setenv("GEMINI_SEARCH_30D_LIMIT", "4000")
    monkeypatch.setenv("GEMINI_SEARCH_RESERVATION", "3")
    requests, configurations = [], []

    def respond(request):
        requests.append(request)
        candidate = {"content": {"parts": [{"text": "Research " + symbols[len(requests) - 1]}]}}
        if len(requests) == 2:
            candidate["groundingMetadata"] = {"webSearchQueries": ["query"], "groundingChunks": [{}]}
        return httpx.Response(200, json={"candidates": [candidate]})

    def no_local_model():
        pytest.fail("Daily must not use a local LLM")

    monkeypatch.setattr("telegram_bot.llm_factory", no_local_model)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        def create_adapter(**configuration):
            configurations.append(configuration)
            return GeminiAPIWebSearchEngine(api_key="fixture", client=client, **configuration)

        monkeypatch.setattr("services.llm.gemini_api_service.GeminiAPIWebSearchEngine", create_adapter)
        telegram = FakeTelegram()

        class OfflineMonitoring:
            def read(self):
                raise TimeoutError("fixture monitoring offline")

        handle_message(telegram_message(command), 42, FakeBackend(), telegram, quota_reader=OfflineMonitoring())
    assert len(requests) == len(symbols)
    assert configurations == [{"models": ["gemini-3.1-flash-lite"], "timeout": 90}]
    assert len(telegram.messages) == len(symbols) + 2
    for index, symbol in enumerate(symbols, 1):
        assert symbol in telegram.messages[index][1]
        assert f"Research {symbol}" in telegram.messages[index][1]
        assert ("Google Search:" in telegram.messages[index][1]) == (index == 2)
    for _, message in telegram.messages:
        assert "Material testowy AI." not in message
        assert "Zrodla i twierdzenia wymagaja niezaleznej weryfikacji." not in message
        assert "brak potwierdzenia" not in message
        assert "Odpowiedz modelu nie zostala potwierdzona aktualnymi zrodlami." not in message
    assert "📊 Status limitów" in telegram.messages[-1][1]
    assert f"• Wykorzystano: {3 + len(symbols) - 1} / 4000" in telegram.messages[-1][1]
    assert f"• Zapytania z metadanych Gemini: {len(symbols) - 1}" in telegram.messages[-1][1]
    assert "• Szacowane jednostki: 3" in telegram.messages[-1][1]
    assert "Briefingi" in telegram.messages[-1][1]
    assert "Monitoring" not in telegram.messages[-1][1]
    assert telegram.parse_modes[-1] == "HTML"
    db.expire_all()
    records = db.scalars(select(Briefing)).all()
    assert len(records) == len(symbols) + 1
    assert all(record.delivery_status == "sent" for record in records)
    assert {db.get(Instrument, record.instrument_id).symbol for record in records
            if record.report_type == "instrument_note"} == set(symbols)
    notes = {db.get(Instrument, record.instrument_id).symbol: record for record in records
             if record.report_type == "instrument_note"}
    for index, symbol in enumerate(symbols, 1):
        note = notes[symbol]
        assert note.summary == f"Research {symbol}"
        assert note.payload["summary_bullets"] == [f"Research {symbol}"]
        assert note.payload["items"][0]["fact_summary"] == f"Research {symbol}"
        assert note.payload["items"][0]["item_type"] == (
            "research_text" if index == 2 else "research_unconfirmed"
        )


@pytest.mark.parametrize("text", ["/ask@eclipsis Dlaczego PKO spada?", "Dlaczego PKO spada?"])
def test_ask_runs_gemini_then_ollama_end_to_end(monkeypatch, text):
    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    calls = []

    def respond(request):
        if request.url.host == "generativelanguage.googleapis.com":
            assert request.headers["x-goog-api-key"] == "test-api-key"
            assert "Dlaczego PKO spada?" in request.content.decode()
            assert "Model paraphrase" not in request.content.decode()
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={"candidates": [{"content": {
                "parts": [{"text": "Web answer"}],
            }}]})
        if request.method == "GET":
            return httpx.Response(200, json={"models": []})
        calls.append(json_payload := json.loads(request.content))
        assert "Web answer" in json_payload["prompt"]
        return httpx.Response(200, json={"response": "Podsumowanie"})

    telegram, backend = FakeTelegram(), FakeBackend()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        search = GeminiAPIWebSearchEngine(client=client)
        llm = OllamaLLMService(client=client)
        handle_message(
            telegram_message(text), 42, backend, telegram, web_search=search, llm=llm,
            intent_parser=mapped_intent_parser("ask.query", {"question": "Model paraphrase"}),
        )
    assert telegram.messages == [(100, "Podsumowanie")]
    assert calls and backend.calls == []


@pytest.mark.parametrize("text,user_id,chat_type", [
    ("/ask Question", 7, "private"), ("/ask Question", 42, "group"),
    ("/ask", 42, "private"), ("/ask " + "x" * 4001, 42, "private"),
])
def test_ask_checks_authorization_and_input_before_calling_engines(text, user_id, chat_type):
    class NeverSearch:
        def ask(self, question):
            pytest.fail("Search must not be called")

    telegram = FakeTelegram()
    handle_message(telegram_message(text, user_id, chat_type), 42, FakeBackend(), telegram,
                   web_search=NeverSearch())
    assert len(telegram.messages) == 1


@pytest.mark.parametrize("search_fails", [True, False])
@pytest.mark.parametrize("text", ["/ask Question", "Question"])
def test_ask_handles_search_failure_and_local_fallback(search_fails, monkeypatch, text):
    monkeypatch.setenv("RETRY_BACKOFF_SECONDS", "0")

    class Search:
        def ask(self, question):
            if search_fails:
                raise ServiceError("timeout", "timeout")
            return "Raw answer"

    class Formatter:
        def format_response(self, text, prompt):
            raise ServiceError("offline", "connection")

    telegram = FakeTelegram()
    handle_message(
        telegram_message(text), 42, FakeBackend(), telegram,
        web_search=Search(), llm=Formatter(),
        intent_parser=mapped_intent_parser("ask.query", {"question": "Question"}),
    )
    if search_fails:
        # One retry notice for the transient timeout, then the error card.
        assert len(telegram.messages) == 2
        assert "ponawiam" in telegram.messages[0][1]
        assert "⏱️" in telegram.messages[1][1] and "/ask Question" in telegram.messages[1][1]
    else:
        assert "📡" in telegram.messages[0][1] and "Formatowanie" in telegram.messages[0][1]
        assert telegram.messages[1:] == [(100, "Raw answer")]


def test_strict_router_disables_transient_ask_retries(monkeypatch):
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "true")

    class RoutedSearch:
        strict_search_router = True

        def __init__(self):
            self.calls = 0

        def ask(self, question):
            self.calls += 1
            raise ServiceTimeoutError("uncertain send result")

    search = RoutedSearch()
    notifications = []
    result = _ask_question(
        "Question", search, None, notifications.append,
        retry=RetryPolicy(max_attempts=3, backoff_seconds=0),
    )
    assert result is None
    assert search.calls == 1
    assert notifications


def test_ask_splits_long_response_without_losing_content():
    class Search:
        def ask(self, question):
            return "x" * 8000

    class Formatter:
        def format_response(self, text, prompt):
            return text

    telegram = FakeTelegram()
    handle_message(telegram_message("/ask Question"), 42, FakeBackend(), telegram,
                   web_search=Search(), llm=Formatter())
    assert len(telegram.messages) == 3
    assert all(len(text) <= 3900 for _, text in telegram.messages)
    assert "".join(text for _, text in telegram.messages) == "x" * 8000
    assert telegram.parse_modes == ["HTML"] * 3


def test_commands_cover_start_health_portfolio_and_watchlist():
    backend = FakeBackend()
    telegram = FakeTelegram()
    for command in ("/start", "/health", "/portfolio", "/watchlist"):
        handle_message(telegram_message(command), 42, backend, telegram)

    assert len(telegram.messages) == 4
    answer = telegram.messages[0][1]
    assert answer.startswith("Eclipsis jest gotowy. Komendy:\n")
    command_lines = answer.split("Komendy:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert command_lines == [
        "/quota", "/portfolio", "/fx", "/exposure", "/results_ledger",
        "/results_365", "/results_yearly", "/daily", "/weekly", "/refresh_prices",
    ]
    assert all(line.startswith("/") and "-" not in line for line in command_lines)
    assert telegram.messages[1][1] == "Backend działa."
    portfolio = telegram.messages[2][1]
    assert portfolio.startswith("<pre>") and portfolio.endswith("</pre>")
    assert "Portfel" in portfolio
    assert "VWCE" in portfolio
    assert "10,0000" in portfolio and "4 320,00" in portfolio and "EUR" in portfolio
    assert "—" in portfolio
    assert "❌" in portfolio and "Notowanie:" in portfolio
    assert telegram.parse_modes[2] == "HTML"
    assert telegram.messages[3][1] == "Watchlista (1):\nVWCE\n  cena: brak danych"
    assert backend.calls == ["health", "portfolio", "instruments", "watchlist"]


def test_quota_never_constructs_or_reads_cloud_monitoring(monkeypatch):
    def unexpected_monitoring():
        pytest.fail("Quota must not instantiate Cloud Monitoring")

    monkeypatch.setattr("services.llm.cloud_monitoring.default_monitoring_reader", unexpected_monitoring)
    telegram = FakeTelegram()
    handle_message(telegram_message("/quota"), 42, FakeBackend(), telegram)
    text = telegram.messages[0][1]
    assert "Monitoring" not in text
    assert "Ostatnia próbka" not in text
    assert "Projekt:" not in text
    assert "Status limitów" in text


def test_quota_command_matches_compact_layout_and_requires_private_chat(monkeypatch):
    ledger = SimpleNamespace(
        snapshot=lambda: {
            "used": 57, "limit": 4000, "remaining": 3943,
            "observed_queries": 12, "estimated_units": 45, "reservation": 3,
        },
        usage_by_purpose=lambda: [
            {"purpose": "daily_briefing", "http_attempts": 3, "observed_queries": 0,
             "estimated_units": 9, "unknown_http_attempts": 0},
            {"purpose": "instrument_lookup", "http_attempts": 1, "observed_queries": 0,
             "estimated_units": 3, "unknown_http_attempts": 0},
            {"purpose": "legacy", "http_attempts": 17, "observed_queries": 12,
             "estimated_units": 33, "unknown_http_attempts": 0},
        ],
    )
    monkeypatch.setattr("services.llm.usage_ledger.GeminiUsageLedger.from_env", lambda: ledger)
    limiter = SimpleNamespace(limit=100, current_count=lambda: 0,
                              clock=lambda: datetime(2026, 10, 19, 12, tzinfo=timezone.utc))
    monkeypatch.setattr("telegram_bot.DailyUsageLimiter.from_env", lambda *args: limiter)
    monkeypatch.setenv("GEMINI_API_MODELS", "gemini-3.1-flash-lite")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "false")
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    reader = SimpleNamespace(read=lambda: SimpleNamespace(
        status="stale", latest_sample_age_seconds=3472, project_id="fixture-project",
    ))
    telegram, backend = FakeTelegram(), FakeBackend()
    handle_message(
        telegram_message("/quota"), 42, backend, telegram,
        quota_reader=reader,
    )
    assert telegram.messages[0][1] == (
        "📊 Status limitów\n\n🔎 Search · ostatnie 30 dni\n"
        "• Wykorzystano: 57 / 4000\n• Pozostało: 3943\n"
        "• Zapytania z metadanych Gemini: 12\n• Szacowane jednostki: 45\n"
        "• Rezerwa na próbę: 3\n\n🤖 Gemini\n• Próby API: 0 / 100\n"
        "• Dzień rozliczeniowy: 19.10.2026 (Pacific)\n• Model: gemini-3.1-flash-lite\n\n"
        "🌐 Wywołania według celu · ostatnie 30 dni\n"
        f"<pre>{'Cel':<12} {'API':>4} {'Search':>7} {'Szacowane':>10}\n"
        f"{'Briefingi':<12} {3:>4} {0:>7} {9:>10}\n"
        f"{'Mapowanie':<12} {1:>4} {0:>7} {3:>10}\n"
        f"{'Historyczne':<12} {17:>4} {12:>7} {33:>10}</pre>\n\n"
        "⚙️ Konfiguracja\n• Router: OFF\n• Google Search: ON"
    )
    assert telegram.parse_modes == ["HTML"]
    assert backend.calls == []

    handle_message(
        telegram_message("/quota", chat_type="group"), 42, backend, telegram,
        quota_reader=reader,
    )
    assert telegram.messages[-1][1] == "Dla bezpieczeństwa użyj bota w prywatnej rozmowie."


def test_quota_does_not_reconcile_different_remote_and_local_units(monkeypatch):
    observed = datetime(2026, 10, 15, 19, 1, tzinfo=timezone.utc)
    observation = type("Observation", (), {
        "metric_type": "generativelanguage.googleapis.com/quota/search/usage",
        "metric_kind": "DELTA",
        "unit": "1",
        "value": 900,
        "dimensions": {"window": "rolling_30d", "metric_labels": {"pool": "REDACTED"}},
        "observed_at": observed,
        "reason": None,
    })()
    report = type("Report", (), {
        "status": "ok",
        "project_id": "fixture-project",
        "scope": "GCP project",
        "source": "Google Cloud Monitoring",
        "daily_window": (observed.replace(hour=7), observed),
        "monthly_window": (observed - timedelta(days=30), observed),
        "latest_sample_age_seconds": 60,
        "observations": (observation,),
        "reason": None,
    })()
    reader = type("Reader", (), {"read": lambda self: report})()
    telegram = FakeTelegram()
    handle_message(
        telegram_message("/quota"), 42, FakeBackend(), telegram, quota_reader=reader,
    )
    text = telegram.messages[0][1]
    assert telegram.parse_modes[0] == "HTML"
    assert "• Wykorzystano: 0 / 4000" in text
    assert "• Pozostało: 4000" in text
    assert "Brak danych o wywołaniach API." in text
    assert "⚠️ Uwagi" not in text
    assert "900" not in text
    assert "Monitoring" not in text
    assert "fixture-project" not in text
    assert "search/usage" not in text


def test_quota_html_escapes_text_and_keeps_table_monospace():
    from telegram_bot import _format_quota_html

    formatted = _format_quota_html(
        "📊 Status limitów\n\n🌐 Wywołania według celu · ostatnie 30 dni\n"
        "Cel API\n<private> & test\n\n⚙️ Konfiguracja"
    )
    assert "&lt;private&gt; &amp; test" in formatted
    assert "<pre>Cel API\n&lt;private&gt; &amp; test</pre>" in formatted


def test_quota_marks_unavailable_data_instead_of_reporting_zero(monkeypatch):
    def unavailable():
        raise ServiceError("fixture", "usage_storage")

    def unavailable_monitoring():
        raise TimeoutError("fixture")

    monkeypatch.setattr("services.llm.usage_ledger.GeminiUsageLedger.from_env", unavailable)
    reader = SimpleNamespace(read=unavailable_monitoring)
    telegram = FakeTelegram()
    handle_message(telegram_message("/quota"), 42, FakeBackend(), telegram, quota_reader=reader)
    text = telegram.messages[0][1]
    assert "• Wykorzystano: niedostępne" in text
    assert "• Pozostało: niedostępne" in text
    assert "Rejestr zużycia niedostępny (ServiceError)" in text
    assert "Monitoring" not in text
    assert "• Wykorzystano: 0" not in text


def test_quota_splits_long_report_without_losing_tail_or_exceeding_message_limit(monkeypatch):
    import telegram_bot

    report = "Monitoring " + "x" * 8000 + "\nremaining free allowance UNKNOWN"
    monkeypatch.setattr(telegram_bot, "_quota_status", lambda reader: report)
    telegram = FakeTelegram()
    handle_message(
        telegram_message("/quota"), 42, FakeBackend(), telegram,
        quota_reader=object(),
    )
    messages = [text for _, text in telegram.messages]
    assert len(messages) == 3
    assert "".join(messages) == report
    assert telegram.parse_modes == [None, None, None]
    assert all(len(text) <= telegram_bot.MAX_MESSAGE_LENGTH for text in messages)


def test_empty_data_is_explicit_and_private_chat_is_required():
    backend = FakeBackend({"total": 0, "items": []})
    telegram = FakeTelegram()
    handle_message(telegram_message("/portfolio"), 42, backend, telegram)
    handle_message(telegram_message("/watchlist"), 42, backend, telegram)
    handle_message(
        telegram_message("/portfolio", chat_type="group"), 42, backend, telegram
    )

    assert telegram.messages[0][1] == "<pre>Portfel jest pusty — brak danych.</pre>"
    assert telegram.parse_modes[0] == "HTML"
    assert telegram.messages[1:] == [
        (100, "Watchlista jest pusta — brak danych."),
        (100, "Dla bezpieczeństwa użyj bota w prywatnej rozmowie."),
    ]


def test_backend_failures_are_reported_to_user():
    backend = FakeBackend(error=BackendError("Backend niedostępny."))
    telegram = FakeTelegram()

    handle_message(telegram_message("/health"), 42, backend, telegram)

    assert telegram.messages[0][1] == "Błąd backendu: Backend niedostępny."


def test_settings_require_token_and_numeric_user_id(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("BACKEND_BASE_URL", "https://backend.example")

    assert Settings.from_env() == Settings("test-token", 42, "https://backend.example")

    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "not-an-id")
    with pytest.raises(ValueError, match="TELEGRAM_ALLOWED_USER_ID"):
        Settings.from_env()
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("BACKEND_BASE_URL", "http://")
    with pytest.raises(ValueError, match="BACKEND_BASE_URL"):
        Settings.from_env()


def test_backend_client_rejects_invalid_response_and_http_errors():
    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="not json")
        ),
    ) as invalid_json:
        backend = BackendClient("http://backend", client=invalid_json)
        with pytest.raises(BackendError, match="nieprawidłową odpowiedź"):
            backend.health()

    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(503, json={"detail": "Unavailable"})
        ),
    ) as unavailable:
        backend = BackendClient("http://backend", client=unavailable)
        with pytest.raises(BackendError, match="HTTP 503"):
            backend.health()


def test_backend_client_rejects_malformed_list_contract():
    response = httpx.Response(
        200, json={"total": 1, "items": []}, request=httpx.Request("GET", "/")
    )
    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(lambda request: response),
    ) as client:
        backend = BackendClient("http://backend", client=client)
        with pytest.raises(BackendError, match="nieprawidłowy ledger portfela"):
            backend.portfolio()


def test_backend_client_portfolio_reads_active_positions_from_ledger():
    payload = {
        "base_currency": "PLN", "as_of": "2026-11-10T12:00:00Z", "positions": [
            {
                "symbol": "PKO", "broker": "MBANK", "account_type": "STANDARD",
                "currency": "PLN", "quantity": "5", "cost_basis_base": "250",
                "realized_gain_base": "0", "dividends_net_base": "0", "fees_base": "0",
                "commissions_base": "0", "fx_fees_base": "0", "taxes_base": "0",
            },
            {
                "symbol": "OLD", "broker": "MBANK", "account_type": "STANDARD",
                "currency": "PLN", "quantity": "0", "cost_basis_base": "0",
                "realized_gain_base": "0", "dividends_net_base": "0", "fees_base": "0",
                "commissions_base": "0", "fx_fees_base": "0", "taxes_base": "0",
            },
        ],
    }

    def respond(request):
        assert request.url.path == "/portfolio-ledger/summary"
        return httpx.Response(200, json=payload)

    with httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(respond),
    ) as client:
        portfolio = BackendClient("http://backend", client=client).portfolio()

    assert portfolio["total"] == 1
    assert portfolio["items"][0]["symbol"] == "PKO"
    assert portfolio["items"][0]["cost_basis_base"] == "250"


def test_backend_prepares_target_quantity_change_as_trade_delta():
    backend = BackendClient("http://backend", client=httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={})
        ),
    ))
    backend.portfolio = lambda: {"items": [{
        "symbol": "PKO", "broker": "MBANK", "account_type": "STANDARD",
        "quantity": "5", "currency": "PLN",
    }]}
    backend.instruments = lambda: {"items": [{
        "symbol": "PKO", "name": "PKO BP", "currency": "PLN",
    }]}
    backend.watchlist = lambda: {"items": []}

    plan = backend.prepare_action_plan(
        deterministic_plan("zmień ilość PKO w portfolio na 3 akcje po 52 PLN")
    )

    assert plan.actions[0].type == "portfolio_remove"
    assert plan.actions[0].quantity == 2
    assert plan.actions[0].avg_price == 52
    assert plan.actions[0].broker == "MBANK"
    assert plan.actions[0].account_type == "STANDARD"
    backend.client.close()


def test_backend_requires_broker_and_account_for_first_ledger_position():
    backend = BackendClient("http://backend", client=httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={})
        ),
    ))
    backend.portfolio = lambda: {"items": []}
    backend.instruments = lambda: {"items": [{
        "symbol": "PKO", "name": "PKO BP", "currency": "PLN",
    }]}
    backend.watchlist = lambda: {"items": []}

    with pytest.raises(Clarification, match="podaj brokera i typ rachunku"):
        backend.prepare_action_plan(deterministic_plan("kupiłem 5 akcji PKO po 52 PLN"))
    backend.client.close()


def test_backend_executes_foreign_trade_as_ledger_event_with_fx_rate():
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/instruments/EUR/PLN/prices":
            return httpx.Response(200, json={"latest": {"price": "4.3"}})
        assert request.url.path == "/portfolio-ledger/events"
        assert request.method == "POST"
        return httpx.Response(201, json={})

    with httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(respond),
    ) as client:
        backend = BackendClient("http://backend", client=client)
        action = Action(
            type="portfolio_add", instrument_query="VWCE", symbol="VWCE",
            quantity=Decimal("2"), avg_price=Decimal("100"), currency="EUR", broker="MBANK",
            account_type="STANDARD",
        )
        backend.execute_action_plan(ActionPlan(
            confidence=1, actions=(action,), missing_fields=(), needs_confirmation=True,
        ))

    payload = json.loads(requests[-1].content)
    assert payload["event_type"] == "BUY"
    assert payload["symbol"] == "VWCE"
    assert payload["unit_price"] == "100"
    assert payload["fx_rate_to_base"] == "4.3"
    assert payload["broker"] == "MBANK"
    assert payload["account_type"] == "STANDARD"


def test_backend_uses_user_supplied_fx_rate_without_fetching_market_rate():
    requests = []

    def respond(request):
        requests.append(request)
        assert request.url.path == "/portfolio-ledger/events"
        return httpx.Response(201, json={})

    with httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(respond),
    ) as client:
        backend = BackendClient("http://backend", client=client)
        action = Action(
            type="portfolio_add", instrument_query="VWCE", symbol="VWCE",
            quantity=Decimal("0.8145"), avg_price=Decimal("39.2530"),
            currency="EUR", broker="XTB", account_type="IKE",
            fx_rate_to_base=Decimal("4.4552"),
        )
        backend.execute_action_plan(ActionPlan(
            confidence=1, actions=(action,), missing_fields=(), needs_confirmation=True,
        ))

    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert payload["fx_rate_to_base"] == "4.4552"


def callback_for(pending, decision="confirm", user_id=42, chat_id=100, chat_type="private"):
    return {
        "id": "callback-id",
        "from": {"id": user_id},
        "message": {"chat": {"id": chat_id, "type": chat_type}},
        "data": f"{decision}:{pending.token}",
    }


@pytest.mark.parametrize(
    ("command", "items", "action", "symbol"),
    [
        ("/watch vwce.de", [], "watch", "VWCE.DE"),
        ("/unwatch vwce", [{"symbol": "VWCE"}], "unwatch", "VWCE"),
        ("/watch EUR/PLN", [], "watch", "EUR/PLN"),
    ],
)
def test_mutations_require_confirmation_and_execute_only_once(command, items, action, symbol):
    backend = FakeBackend({"total": len(items), "items": items})
    telegram, confirmations = FakeTelegram(), Confirmations()
    handle_message(telegram_message(command), 42, backend, telegram, confirmations)

    assert backend.calls == ["watchlist"]
    pending = confirmations.pending
    assert pending.symbol == symbol
    buttons = telegram.markups[0]["inline_keyboard"][0]
    assert buttons[0]["callback_data"] == f"confirm:{pending.token}"
    assert buttons[1]["callback_data"] == f"cancel:{pending.token}"
    assert len(buttons[0]["callback_data"].encode()) <= 64

    callback = callback_for(pending)
    handle_callback(callback, 42, backend, telegram, confirmations)
    handle_callback(callback, 42, backend, telegram, confirmations)
    assert backend.calls == ["watchlist", "watchlist", (action, symbol)]
    assert ("Wykonano potwierdzony plan" if action == "watch" else "watchlisty.") in telegram.messages[-1][1]
    assert "już obsłużona" in telegram.callbacks[-1][1]


@pytest.mark.parametrize("command", ["/watch", "/unwatch", "/watch A B", "/watch ../bad",
                                          "/watch A" + "B" * 20])
def test_invalid_mutation_arguments_do_not_call_backend(command):
    backend, telegram = FakeBackend(), FakeTelegram()
    handle_message(telegram_message(command), 42, backend, telegram, Confirmations())
    assert "Użycie:" in telegram.messages[-1][1]
    assert not backend.calls


@pytest.mark.parametrize(
    ("command", "response", "error"),
    [
        ("/watch VWCE", {"total": 1, "items": [{"symbol": "VWCE"}]}, "już istnieje"),
        ("/unwatch VWCE", {"total": 0, "items": []}, "nie ma na watchliście"),
    ],
)
def test_duplicate_and_missing_watchlist_entry_are_explicit(command, response, error):
    backend, telegram, confirmations = FakeBackend(response), FakeTelegram(), Confirmations()
    handle_message(telegram_message(command), 42, backend, telegram, confirmations)
    assert error in telegram.messages[-1][1]
    assert confirmations.pending is None


@pytest.mark.parametrize("decision", ["cancel", "expired", "replaced", "restart"])
def test_cancel_and_stale_proposals_never_mutate(monkeypatch, decision):
    backend, telegram, confirmations = FakeBackend(), FakeTelegram(), Confirmations()
    monkeypatch.setattr("telegram_bot.time.monotonic", lambda: 100)
    pending = confirmations.propose("unwatch", "VWCE", 42, 100)
    if decision == "expired":
        monkeypatch.setattr("telegram_bot.time.monotonic", lambda: 400)
    elif decision == "replaced":
        confirmations.propose("watch", "AAPL", 42, 100)
    elif decision == "restart":
        confirmations = Confirmations()
    handle_callback(
        callback_for(pending, "cancel" if decision == "cancel" else "confirm"),
        42, backend, telegram, confirmations,
    )
    assert backend.calls == []
    if decision == "cancel":
        assert "nic nie zapisano" in telegram.messages[-1][1]
    else:
        assert "wygasła" in telegram.callbacks[-1][1]


@pytest.mark.parametrize(
    "overrides", [{"user_id": 7}, {"chat_type": "group"}, {"chat_id": 101}],
)
def test_callbacks_are_bound_to_authorized_private_chat(overrides):
    backend, telegram, confirmations = FakeBackend(), FakeTelegram(), Confirmations()
    pending = confirmations.propose("unwatch", "VWCE", 42, 100)
    handle_callback(callback_for(pending, **overrides), 42, backend, telegram, confirmations)
    assert backend.calls == []
    assert confirmations.pending == pending


@pytest.mark.parametrize("command", ["/watch AAPL", "/unwatch VWCE"])
@pytest.mark.parametrize("overrides", [{"user_id": 7}, {"chat_type": "group"}])
def test_mutation_commands_require_authorized_private_chat(command, overrides):
    backend, telegram, confirmations = FakeBackend(), FakeTelegram(), Confirmations()
    handle_message(telegram_message(command, **overrides), 42, backend, telegram, confirmations)
    assert backend.calls == []
    assert confirmations.pending is None


def test_confirmation_rechecks_backend_and_consumes_failed_action():
    backend, telegram, confirmations = FakeBackend(), FakeTelegram(), Confirmations()
    handle_message(telegram_message("/unwatch VWCE"), 42, backend, telegram, confirmations)
    pending = confirmations.pending
    backend.response = {"total": 0, "items": []}
    handle_callback(callback_for(pending), 42, backend, telegram, confirmations)
    assert backend.calls == ["watchlist", "watchlist"]
    assert "nie ma na watchliście" in telegram.messages[-1][1]
    assert confirmations.pending is None


@pytest.mark.parametrize("decision", ["confirm", "cancel"])
def test_callback_acknowledgement_failure_does_not_discard_action(monkeypatch, decision):
    backend = FakeBackend({"total": 0, "items": []})
    telegram, confirmations = FakeTelegram(), Confirmations()
    pending = confirmations.propose("watch", "VWCE", 42, 100)

    def fail_acknowledgement(*args):
        raise TelegramApiError("Telegram API is unavailable")

    monkeypatch.setattr(telegram, "answer_callback", fail_acknowledgement)
    handle_callback(callback_for(pending, decision), 42, backend, telegram, confirmations)
    assert confirmations.pending is None
    if decision == "confirm":
        assert backend.calls == ["watchlist", ("watch", "VWCE")]
        assert telegram.messages[-1][1] == "Dodano VWCE do watchlisty."
    else:
        assert backend.calls == []
        assert "nic nie zapisano" in telegram.messages[-1][1]
    with pytest.raises(TelegramApiError):
        handle_callback(callback_for(pending, decision), 42, backend, telegram, confirmations)
    assert len(telegram.messages) == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [(409, "już na watchliście"), (404, "nie ma na watchliście"),
     (422, "nieprawidłowy symbol"), (503, "Wynik zmiany może być nieznany")],
)
def test_mutation_http_errors_are_not_silent_successes(status, expected):
    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(lambda request: httpx.Response(status)),
    ) as client:
        backend = BackendClient("http://backend", client=client)
        with pytest.raises(BackendError, match=expected):
            backend.mutate_watchlist("watch", "VWCE")


def test_backend_mutation_endpoints_and_forex_encoding():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(201 if request.method == "POST" else 204)

    with httpx.Client(base_url="http://backend", transport=httpx.MockTransport(respond)) as client:
        backend = BackendClient("http://backend", client=client)
        backend.mutate_watchlist("watch", "EUR/PLN")
        backend.mutate_watchlist("unwatch", "EUR/PLN")
    assert requests[0].url.path == "/watchlist"
    assert requests[0].content == b'{"symbol":"EUR/PLN"}'
    assert requests[1].method == "DELETE"
    assert requests[1].url.raw_path == b"/watchlist/EUR%2FPLN"


@pytest.mark.parametrize("portfolio", [True, False])
@pytest.mark.parametrize(
    ("days_ago", "status"),
    [(0, "dane dzienne z dziś (nie live)"), (3, "nieaktualna"), (-1, "czas w przyszłości")],
)
def test_price_freshness_distinguishes_quote_time_from_fetch_time(portfolio, days_ago, status):
    now = datetime.now(timezone.utc)
    timestamp = (now - timedelta(days=days_ago)).replace(hour=0, minute=0)
    payload = {"latest": {
        "price": "123.45", "currency": "EUR", "source": "yfinance",
        "timestamp": timestamp.isoformat(), "fetched_at": now.isoformat(),
    }}
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=payload)

    with httpx.Client(base_url="http://backend", transport=httpx.MockTransport(respond)) as client:
        backend = BackendClient("http://backend", client=client)
        response = FakeBackend().portfolio() if portfolio else FakeBackend().watchlist()
        answer = _format_list(response, portfolio, backend)
    assert status in answer
    assert "źródło: yfinance" in answer
    from services.time_display import format_warsaw_iso_minute
    assert f"czas ceny: {format_warsaw_iso_minute(timestamp)}" in answer
    assert f"pobrano: {format_warsaw_iso_minute(now)}" in answer
    assert requests[0].url.path == "/instruments/VWCE/prices"
    assert requests[0].url.query == b"limit=1"


@pytest.mark.parametrize(
    ("response", "expected"),
    [(httpx.Response(404), "brak danych"),
     (httpx.Response(503), "status niedostępny"),
     (httpx.Response(200, json={"latest": None}), "brak danych"),
     (httpx.Response(200, json={"latest": {"price": "1", "timestamp": "bad"}}),
      "aktualność nieznana"),
     (httpx.Response(200, json={"latest": []}), "nieprawidłowe dane")],
)
def test_price_missing_and_unknown_statuses_are_explicit(response, expected):
    with httpx.Client(
        base_url="http://backend", transport=httpx.MockTransport(lambda request: response),
    ) as client:
        assert expected in _format_price(BackendClient("http://backend", client), "VWCE")


def test_large_list_keeps_message_limit_and_reports_omitted_items():
    backend = FakeBackend()
    response = {"total": 100, "items": [
        {"symbol": f"SYM{i}", "name": "x" * 160} for i in range(100)
    ]}
    answer = _format_list(response, False, backend)
    assert len(answer) <= 3900
    assert "Pokazano" in answer
    assert "z 100 pozycji" in answer


def test_portfolio_report_uses_fx_style_names_table_and_html():
    from html import unescape

    from services.telegram_currency_formatting import (
        _format_portfolio_report, _report_position_name,
    )
    from telegram_bot import _build_portfolio_report

    backend = FakeBackend({
        "total": 3,
        "items": [
            {
                "symbol": "PKO",
                "name": "Powszechny Zakład",
                "asset_type": "STOCK",
                "quantity": "5",
                "cost_basis_base": "250",
                "currency": "PLN",
                "broker": "BOSSA",
                "account_type": "STANDARD",
            },
            {
                "symbol": "VWCE",
                "name": "Vanguard FTSE All-World UCITS ETF Acc",
                "quantity": "10.0000",
                "cost_basis_base": "4320.00",
                "currency": "EUR",
                "broker": "MBANK",
                "account_type": "STANDARD",
            },
            {
                "symbol": "SXE",
                "name": "Invesco STOXX Europe 600 EMU UCITS ETF",
                "quantity": "2",
                "cost_basis_base": "640",
                "currency": "EUR",
                "broker": "XTB",
                "account_type": "STANDARD",
            },
        ],
    })
    backend.instruments = lambda: {
        "total": 1,
        "items": [{"symbol": "VWCE", "name": "ignored", "asset_type": "ETF"}],
    }
    quoted = datetime.now(timezone.utc).replace(hour=15, minute=30, second=0, microsecond=0)
    fetched = quoted + timedelta(hours=2)

    def prices(symbol):
        if symbol == "VWCE":
            return {"latest": {
                "price": "123.45", "currency": "EUR", "source": "yfinance",
                "timestamp": quoted.isoformat(), "fetched_at": fetched.isoformat(),
            }}
        if symbol == "SXE":
            return {"latest": {
                "price": "90", "currency": "EUR", "source": "yfinance",
                "timestamp": quoted.isoformat(),
                "fetched_at": (fetched - timedelta(minutes=30)).isoformat(),
            }}
        return {"latest": None}

    backend.prices = prices
    telegram = FakeTelegram()
    handle_message(telegram_message("/portfolio"), 42, backend, telegram)

    assert telegram.parse_modes == ["HTML"]
    answer = unescape(telegram.messages[0][1].removeprefix("<pre>").removesuffix("</pre>"))
    assert answer == _build_portfolio_report(backend, backend.portfolio())
    assert answer.splitlines()[0] == "Portfel"
    assert "Nazwa" in answer and "Wal" in answer and "Ilość" in answer
    assert "Broker" in answer and "Rach." not in answer and "Koszt PLN" in answer and "Cena" in answer
    from services.time_display import format_warsaw
    assert "Notowanie:" in answer and format_warsaw(fetched) in answer
    assert format_warsaw(quoted) not in answer
    assert "✅ dziś CET · ❌ starsze / brak" in answer
    assert "Vanguard FTSE Al…" in answer
    assert "Europe 600" in answer
    assert "Invesco" not in answer and "STOXX" not in answer and "EMU" not in answer
    assert "VWCE" not in answer
    assert "PKO" in answer and "Powszechny" not in answer
    assert "123,45" in answer and "123,45 EUR" not in answer
    assert "10,0000" in answer and "4 320,00" in answer and "108,00" not in answer
    assert answer.count("✅") >= 2
    assert "❌" in answer
    # EUR names before PLN ticker.
    assert answer.index("Europe 600") < answer.index("Vanguard FTSE Al…") < answer.index("\nPKO ")
    assert _report_position_name({
        "symbol": "SXE",
        "name": "Invesco STOXX Europe 600 EMU UCITS ETF",
    }) == "Europe 600"
    plain = _format_portfolio_report(
        backend.portfolio(),
        {
            "VWCE": {"display": "123,45", "fresh": True, "fetched_at": fetched},
            "SXE": {"display": "90,00", "fresh": True, "fetched_at": fetched},
            "PKO": {"display": "—", "fresh": False, "fetched_at": None},
        },
        [],
    )
    assert "Vanguard FTSE Al…" in plain
    assert "Notowanie:" in plain and "✅" in plain and "❌" in plain
    assert "Wal" in plain


def test_telegram_client_sends_inline_keyboard_and_acknowledges_callbacks(monkeypatch):
    calls = []
    telegram = TelegramClient("test-token")
    monkeypatch.setattr(telegram, "_call", lambda method, data: calls.append((method, data)))
    markup = {"inline_keyboard": [[{"text": "Anuluj", "callback_data": "cancel:123"}]]}
    telegram.send_message(100, "Propozycja", markup)
    telegram.answer_callback("callback-id", "Anulowano.")
    telegram.set_commands()
    assert calls == [
        ("sendMessage", {"chat_id": 100, "text": "Propozycja", "reply_markup": markup}),
        ("answerCallbackQuery", {"callback_query_id": "callback-id", "text": "Anulowano."}),
        ("setMyCommands", {"commands": [
            {"command": command, "description": description}
            for command, description in BOT_COMMANDS
        ]}),
    ]
    telegram.client.close()


def test_polling_dispatches_callbacks_and_messages(monkeypatch):
    backend, telegram = FakeBackend({"total": 0, "items": []}), FakeTelegram()
    offsets = []

    def get_updates(offset):
        offsets.append(offset)
        if offset is None:
            return [{"update_id": 1, "message": telegram_message("/watch AAPL")}]
        if offset == 2:
            data = telegram.markups[0]["inline_keyboard"][0][0]["callback_data"]
            return [{"update_id": 2, "callback_query": {
                "id": "callback-id", "from": {"id": 42},
                "message": {"chat": {"id": 100, "type": "private"}}, "data": data,
            }}]
        raise KeyboardInterrupt

    telegram.get_updates = get_updates
    monkeypatch.setattr("telegram_bot.TelegramClient", lambda token: telegram)
    monkeypatch.setattr("telegram_bot.BackendClient", lambda url: backend)
    with pytest.raises(KeyboardInterrupt):
        run_polling(Settings("test-token", 42, "http://backend"))
    assert telegram.command_menu == BOT_COMMANDS
    assert backend.calls == ["watchlist", "watchlist", ("watch", "AAPL")]
    assert offsets == [None, 2, 3]


def test_polling_continues_when_command_menu_configuration_fails(monkeypatch):
    telegram = FakeTelegram()
    telegram.command_menu_error = TelegramApiError("Telegram API is unavailable")
    telegram.get_updates = lambda offset: (_ for _ in ()).throw(KeyboardInterrupt())
    monkeypatch.setattr("telegram_bot.TelegramClient", lambda token: telegram)
    monkeypatch.setattr("telegram_bot.BackendClient", lambda url: FakeBackend())

    with pytest.raises(KeyboardInterrupt):
        run_polling(Settings("test-token", 42, "http://backend"))


def test_polling_explicitly_requests_callback_updates(monkeypatch):
    telegram = TelegramClient("test-token")
    calls = []
    monkeypatch.setattr(
        telegram, "_call", lambda method, data: calls.append((method, data)) or [],
    )
    assert telegram.get_updates(123) == []
    assert calls == [("getUpdates", {
        "timeout": 25, "allowed_updates": ["message", "callback_query"], "offset": 123,
    })]
    telegram.client.close()


def test_xtb_document_preview_requires_confirmation_before_commit(monkeypatch):
    import telegram_bot

    event = LedgerTradeCreate(
        event_type="BUY", symbol="VWCE.DE", broker="XTB", account_type="IKE",
        quantity=Decimal("1"), unit_price=Decimal("50"), currency="EUR",
        fx_rate_to_base=Decimal("4.5"),
        occurred_at=datetime(2026, 1, 1, 10),
        notes="XTB source_id=123",
    )
    monkeypatch.setattr(
        telegram_bot, "parse_xtb_workbook",
        lambda name, content: XtbImportBatch("IKE", [event], 3),
    )
    backend, telegram, confirmations = FakeBackend(), FakeTelegram(), Confirmations()
    telegram.document_content = b"xlsx"
    message = {
        "from": {"id": 42}, "chat": {"id": 100, "type": "private"},
        "document": {
            "file_id": "file-id", "file_name": "IKE_12345678.xlsx", "file_size": 4,
        },
    }

    handle_message(message, 42, backend, telegram, confirmations)

    assert telegram.downloads == ["file-id"]
    assert backend.calls[0][0] == "preview_xtb_import"
    assert "pominięte jako duplikaty: 1" in telegram.messages[-1][1]
    markup = telegram.markups[-1]
    assert markup is not None
    callback_data = markup["inline_keyboard"][0][0]["callback_data"]
    assert backend.calls.count("commit_xtb_import") == 0

    handle_callback({
        "id": "callback-id", "from": {"id": 42},
        "message": {"chat": {"id": 100, "type": "private"}},
        "data": callback_data,
    }, 42, backend, telegram, confirmations)

    assert backend.calls[-1][0] == "commit_xtb_import"
    assert "zapisano 2 zdarzeń" in telegram.messages[-1][1]


def test_unauthorized_xtb_document_is_not_downloaded_or_parsed(monkeypatch):
    telegram = FakeTelegram()
    handle_message({
        "from": {"id": 7}, "chat": {"id": 100, "type": "private"},
        "document": {
            "file_id": "file-id", "file_name": "IKE_12345678.xlsx", "file_size": 4,
        },
    }, 42, FakeBackend(), telegram)
    assert telegram.downloads == []
    assert telegram.messages[-1][1] == "Brak autoryzacji."


def test_telegram_document_download_checks_path_and_enforces_size_limit(monkeypatch):
    telegram = TelegramClient("test-token")
    calls = []

    def metadata(method, data):
        assert method == "getFile"
        calls.append(data)
        return {"file_path": "documents/report.xlsx", "file_size": 4}

    monkeypatch.setattr(telegram, "_call", metadata)
    telegram.client.close()
    telegram.client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"xlsx"),
    ))
    assert telegram.download_document("file-id") == b"xlsx"
    assert calls == [{"file_id": "file-id"}]
    telegram.client.close()

    telegram = TelegramClient("test-token")
    monkeypatch.setattr(telegram, "_call", lambda *_: {
        "file_path": "../outside.xlsx", "file_size": 4,
    })
    with pytest.raises(TelegramApiError, match="ścieżkę"):
        telegram.download_document("file-id")
    telegram.client.close()


def test_timeout_after_mutation_does_not_retry_or_report_success():
    requests = []

    def respond(request):
        requests.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"total": 0, "items": []})
        raise httpx.ReadTimeout("timeout", request=request)

    telegram, confirmations = FakeTelegram(), Confirmations()
    with httpx.Client(base_url="http://backend", transport=httpx.MockTransport(respond)) as client:
        backend = BackendClient("http://backend", client)
        pending = confirmations.propose("watch", "VWCE", 42, 100)
        handle_callback(callback_for(pending), 42, backend, telegram, confirmations)
        handle_callback(callback_for(pending), 42, backend, telegram, confirmations)
    assert requests == ["GET", "POST"]
    assert "Wynik zmiany może być nieznany" in telegram.messages[-1][1]
    assert confirmations.pending is None


def test_bot_watchlist_and_prices_with_real_backend(client, db):
    db.add(Instrument(symbol="EUR/PLN", name="Euro / PLN", asset_type="FOREX", currency="PLN"))
    db.commit()
    backend = BackendClient("http://backend", client=client)
    telegram, confirmations = FakeTelegram(), Confirmations()
    handle_message(telegram_message("/watch eur/pln"), 42, backend, telegram, confirmations)
    assert client.get("/watchlist").json()["total"] == 0
    handle_callback(callback_for(confirmations.pending), 42, backend, telegram, confirmations)
    assert client.get("/watchlist/EUR/PLN").status_code == 200

    handle_message(telegram_message("/watchlist"), 42, backend, telegram, confirmations)
    assert "cena: brak danych" in telegram.messages[-1][1]
    assert "None" not in telegram.messages[-1][1]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(PriceHistory(
        symbol="EUR/PLN", price="4.25", currency="PLN", source="twelvedata",
        timestamp=now - timedelta(days=3), fetched_at=now,
    ))
    db.commit()
    handle_message(telegram_message("/watchlist"), 42, backend, telegram, confirmations)
    assert "źródło: twelvedata" in telegram.messages[-1][1]
    assert "nieaktualna" in telegram.messages[-1][1]
    from services.time_display import format_warsaw_iso_minute
    assert f"pobrano: {format_warsaw_iso_minute(now)}" in telegram.messages[-1][1]
    handle_message(telegram_message("/unwatch EUR/PLN"), 42, backend, telegram, confirmations)
    handle_callback(callback_for(confirmations.pending), 42, backend, telegram, confirmations)
    assert client.get("/watchlist").json()["total"] == 0


def test_main_disables_token_bearing_http_logs(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("BACKEND_BASE_URL", "http://backend")
    for name in ("httpx", "httpcore"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)

    def poll(settings):
        with httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"ok": True, "result": []}),
        )) as client:
            client.post(f"https://api.telegram.org/bot{settings.token}/getUpdates")
        logging.getLogger("httpcore").debug("test-token")

    monkeypatch.setattr("telegram_bot.run_polling", poll)
    with caplog.at_level(logging.DEBUG):
        main()
    assert "test-token" not in caplog.text
