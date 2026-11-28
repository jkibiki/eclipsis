import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from briefing.manual_run import inspect_targets
from main import app
from prices.service import get_price_provider
from services.llm.base import LocalLLMService, ServiceError
from services.llm.factory import LOCAL_LLM_ENGINES, llm_factory
from services.llm.usage_ledger import current_search_purpose
from services.telegram_actions import (
    ActionPlan, Clarification, CONFIRMATION_POLICY, IntentDecision, IntentParser,
    deterministic_plan, prepare_plan, resolve_daily_instrument,
)
from services.time_display import WARSAW, warsaw_today
from telegram_bot import (
    COMMANDS, BackendClient, BackendError, Confirmations, handle_callback, handle_message,
)
from test_telegram_bot import FakeTelegram, callback_for, telegram_message


CATALOG = [
    {"symbol": "PKO", "name": "PKO BP", "currency": "PLN"},
    {"symbol": "TEST", "name": "Example Company", "currency": "EUR"},
]


class Model(LocalLLMService):
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def format_response(self, text, prompt):
        self.calls.append((text, prompt))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class InstrumentSearch:
    google_search = True

    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.last_response_metadata = {
            "grounding": {"queries": 1, "chunks": 1},
            "sources": [{
                "title": "PZU Investor Relations",
                "uri": "https://www.pzu.pl/relacje-inwestorskie",
            }],
        }

    def ask(self, question):
        self.calls.append(question)
        return self.answer

    def ask_with_instructions(self, question, instructions):
        self.instructions = instructions
        self.purpose = current_search_purpose()
        return self.ask(question)


def model_plan(**overrides):
    return json.dumps({
        "confidence": 0.99,
        "actions": [{"type": "watchlist_add", "instrument_query": "PKO"}],
        "missing_fields": [],
        "needs_confirmation": True,
        **overrides,
    })


def model_decision(**overrides):
    return json.dumps({
        "intent": "read", "method": "portfolio.list", "args": {},
        "confidence": 0.99, "requires_confirmation": False, "missing_fields": [],
        **overrides,
    })


@pytest.mark.parametrize("method,args,expected", [
    ("quota.get", {}, False),
    ("fx.impact", {}, False),
    ("currency.exposure", {}, False),
    ("portfolio.results", {}, False),
    ("portfolio.list", {}, False),
    ("watchlist.list", {}, False),
    ("daily.run", {"selection": "portfolio"}, False),
    ("daily.run", {"instrument_query": "stooxx banks"}, False),
    ("prices.refresh_now", {}, False),
    ("prices.refresh_yesterday", {}, False),
    ("ask.query", {"question": "Dlaczego kurs spada?"}, False),
    ("watchlist.add", {"instrument_query": "PKO"}, True),
    ("watchlist.remove", {"instrument_query": "PKO"}, True),
    ("portfolio.add", {"instrument_query": "PKO", "quantity": 5, "avg_price": 51.2}, True),
    ("portfolio.remove", {"instrument_query": "PKO"}, True),
])
def test_method_policy_overrides_model_confirmation(method, args, expected):
    intent = "write" if expected else "ask" if method == "ask.query" else "read"
    decision = IntentDecision.model_validate_json(model_decision(
        intent=intent, method=method, args=args, requires_confirmation=not expected,
    ))
    assert decision.requires_confirmation is expected
    assert CONFIRMATION_POLICY[method] is expected


@pytest.mark.parametrize("overrides", [
    {"endpoint": "/portfolio"},
    {"args": {"endpoint": "/portfolio"}},
    {"args": []},
    {"method": "execute_sql"},
    {"method": "instrument.create", "intent": "write"},
    {"method": "portfolio.remove"},
    {"confidence": True},
    {"confidence": float("nan")},
    {"confidence": 1.1},
    {"requires_confirmation": "false"},
    {"method": "daily.run", "args": {"selection": "portfolio /watch PKO"}},
    {"method": "daily.run", "args": {"selection": "portfolio", "instrument_query": "PKO"}},
    {"method": "daily.run", "args": {"instrument_query": "   "}},
    {"method": "prices.refresh_now", "args": {"symbol": "PKO"}},
    {"method": "prices.refresh_yesterday", "args": {"date": "2026-10-02"}},
    {"method": "ask.query", "intent": "ask", "args": {"question": 123}},
    {"method": "watchlist.add", "intent": "write", "args": {"instrument_query": "PKO", "quantity": 5}},
    {"method": "portfolio.add", "intent": "write", "args": {"quantity": True}},
])
def test_intent_decision_rejects_untrusted_schema(overrides):
    with pytest.raises(ValidationError):
        IntentDecision.model_validate_json(model_decision(**overrides))


@pytest.mark.parametrize("text,method", [
    ("odśwież ceny", "prices.refresh_now"),
    ("wymuś refresh cen", "prices.refresh_now"),
    ("Proszę odśwież ceny teraz!", "prices.refresh_now"),
    ("odswiez ceny", "prices.refresh_now"),
    ("pobierz ceny za wczoraj", "prices.refresh_yesterday"),
    ("uzupełnij wczorajsze ceny", "prices.refresh_yesterday"),
    ("odśwież ceny za wczoraj", "prices.refresh_yesterday"),
    ("uzupelnij wczorajsze ceny", "prices.refresh_yesterday"),
])
def test_price_intents_are_deterministic_without_model_calls(text, method):
    model = Model(AssertionError("Model must not be used"))
    decision = IntentParser(model).parse(text)
    decision.check_ready()
    assert decision.method == method
    assert decision.args == {}
    assert not decision.requires_confirmation
    assert not model.calls


@pytest.mark.parametrize("text", [
    "nie odświeżaj cen", "czy można odświeżyć ceny?", "pobierz ceny za jutro",
    "pobierz ceny za wczoraj i usuń portfel",
])
def test_unmatched_price_phrases_do_not_execute_deterministic_refresh(text):
    with pytest.raises(Clarification):
        IntentParser().parse(text)


@pytest.mark.parametrize("reply", [
    ServiceError("local timeout", "timeout"),
    "",
    "not JSON",
    model_decision(args={"extra": True}),
])
def test_intent_decision_fallback_on_local_failure_only(reply):
    local, cloud = Model(reply), Model(model_decision())
    decision = IntentParser(local, fallback=cloud).parse("Przedstaw stan moich inwestycji")
    assert decision.method == "portfolio.list"
    assert len(local.calls) == len(cloud.calls) == 1


def test_routing_audit_records_failed_engine_and_fallback_decision(caplog):
    local = Model(ServiceError("local timeout", "timeout"))
    local.engine = "ollama"
    cloud = Model(model_decision())
    cloud.engine = "gemini"
    query = "Przedstaw stan moich inwestycji"

    with caplog.at_level("INFO", logger="eclipsis.ai.routing"):
        IntentParser(local, fallback=cloud).parse(query)

    events = [json.loads(record.message) for record in caplog.records
              if record.name == "eclipsis.ai.routing"]
    assert [(event["engine"], event["outcome"]) for event in events] == [
        ("ollama", "failed"), ("gemini", "decided"),
    ]
    assert all(event["query"] == query for event in events)
    assert events[0]["request_id"] == events[1]["request_id"]
    assert events[0]["request_id"]
    assert events[0]["error_type"] == "ServiceError"
    assert events[0]["error_kind"] == "timeout"
    assert events[1]["method"] == "portfolio.list"


def test_unsupported_primary_intent_is_info_when_fallback_is_expected(caplog):
    local = Model(ServiceError("unsupported", "unsupported_intent"))
    cloud = Model(model_decision())

    with caplog.at_level("INFO", logger="eclipsis.ai.routing"):
        IntentParser(local, fallback=cloud).parse("Przedstaw stan moich inwestycji")

    events = [record for record in caplog.records if record.name == "eclipsis.ai.routing"]
    assert [record.levelname for record in events] == ["INFO", "INFO"]
    assert json.loads(events[0].message)["error_kind"] == "unsupported_intent"


def test_routing_audit_classifies_invalid_model_response(caplog):
    response = model_decision(
        intent="write", method="portfolio.add",
        args={
            "instrument_query": "PKO", "quantity": 1, "avg_price": 51,
            "currency": "PLN", "account_type": "UNKNOWN",
        },
        requires_confirmation=True,
    )
    with caplog.at_level("INFO", logger="eclipsis.ai.routing"):
        with pytest.raises(ValidationError):
            IntentParser(Model(response)).parse(
                "Przedstaw stan moich inwestycji",
            )

    event, = [
        json.loads(record.message) for record in caplog.records
        if record.name == "eclipsis.ai.routing"
    ]
    assert event["outcome"] == "failed"
    assert event["error_type"] == "ValidationError"
    assert event["error_kind"] == "invalid_model_response"
    assert "account_type" in event["error_fields"]


def test_llm_trade_normalizes_user_fields_and_preserves_explicit_fx_rate(bot, client):
    response = client.post("/instruments", json={
        "symbol": "UETW.DE", "name": "MSCI All World", "asset_type": "ETF",
        "currency": "EUR",
    })
    assert response.status_code == 201
    decision = model_decision(
        intent="write", method="portfolio.add",
        args={
            "Ticker": "uetw.de", "Volume": "0,8145", "Price": "39,2530",
            "Currency": "euro", "Broker": "xtb", "Account_Type": "ike",
            "Trade_Date": "26.11.2026", "ExchangeRate": "4,4552",
        },
        requires_confirmation=True,
    )

    send(
        bot,
        "Dodaj zakup 26.11.2026 ETF MSCI All World o tickerze UETW.DE "
        "wolumen 0.8145 po 39.2530 euro po kursie 4.4552 broker XTB account type IKE",
        intent_parser=IntentParser(Model(decision)),
    )

    assert bot[2].pending is not None, bot[1].messages
    action = bot[2].pending.plan.actions[0]
    assert (
        action.symbol, action.quantity, action.avg_price, action.currency,
        action.broker, action.account_type, action.trade_date,
        action.fx_rate_to_base,
    ) == (
        "UETW.DE", Decimal("0.8145"), Decimal("39.2530"), "EUR",
        "XTB", "IKE", date(2026, 11, 26), Decimal("4.4552"),
    )
    assert "kurs do waluty bazowej 4.4552" in bot[1].messages[-1][1]
    assert client.get("/portfolio-ledger/events?symbol=UETW.DE").json()["items"] == []

    confirm(bot)

    event, = client.get("/portfolio-ledger/events?symbol=UETW.DE").json()["items"]
    assert Decimal(event["quantity"]) == Decimal("0.8145")
    assert Decimal(event["unit_price"]) == Decimal("39.2530")
    assert event["currency"] == "EUR"
    assert Decimal(event["fx_rate_to_base"]) == Decimal("4.4552")


def test_short_model_trade_date_requests_clarification():
    decision = model_decision(
        intent="write", method="portfolio.add",
        args={
            "instrument_query": "UETW.DE", "quantity": "0.8145",
            "avg_price": "39.2530", "currency": "EUR", "broker": "XTB",
            "account_type": "IKE", "trade_date": "26.11.20",
        },
        requires_confirmation=True,
    )

    with pytest.raises(Clarification, match="Podaj pełny rok"):
        IntentParser(Model(decision)).parse("Dodaj zakup 26.11.20 UETW.DE")


def test_routing_audit_names_actual_local_fallback_engine(monkeypatch, caplog):
    monkeypatch.setitem(
        LOCAL_LLM_ENGINES, "ollama", lambda: Model(ServiceError("offline", "connection")),
    )
    monkeypatch.setitem(LOCAL_LLM_ENGINES, "lm_studio", lambda: Model(model_decision()))
    monkeypatch.setenv("LOCAL_LLM_FALLBACK", "lm_studio")
    parser = IntentParser(llm_factory(engine="ollama"))

    with caplog.at_level("INFO", logger="eclipsis.ai.routing"):
        parser.parse("Przedstaw stan moich inwestycji")

    events = [json.loads(record.message) for record in caplog.records
              if record.name == "eclipsis.ai.routing"]
    assert [(event["engine"], event["outcome"]) for event in events] == [
        ("ollama", "failed"), ("lm_studio", "decided"),
    ]
    assert len({event["request_id"] for event in events}) == 1


@pytest.mark.parametrize("reply,outcome", [
    (model_decision(confidence=0.4), "clarification"),
    (model_decision(intent="ask", method="ask.query"), "clarification"),
    ("invalid JSON", "failed"),
])
def test_routing_audit_distinguishes_clarification_from_invalid_response(caplog, reply, outcome):
    with caplog.at_level("INFO", logger="eclipsis.ai.routing"):
        try:
            IntentParser(Model(reply)).parse("Przedstaw stan moich inwestycji")
        except ValueError:
            assert outcome == "failed"

    event, = [json.loads(record.message) for record in caplog.records
              if record.name == "eclipsis.ai.routing"]
    assert event["outcome"] == outcome


def test_routing_audit_records_both_engine_failures(caplog):
    parser = IntentParser(Model("invalid JSON"), fallback=Model(ServiceError("offline", "connection")))
    with caplog.at_level("INFO", logger="eclipsis.ai.routing"):
        with pytest.raises(ServiceError):
            parser.parse("Przedstaw stan moich inwestycji")

    events = [json.loads(record.message) for record in caplog.records
              if record.name == "eclipsis.ai.routing"]
    assert [event["stage"] for event in events] == ["primary", "fallback"]
    assert all(event["outcome"] == "failed" for event in events)
    assert len({event["request_id"] for event in events}) == 1


@pytest.mark.parametrize("overrides", [
    {"confidence": 0.4},
    {"missing_fields": ["args.selection"], "method": "daily.run"},
    {"intent": "ask", "method": "ask.query", "args": {}},
    {"intent": "clarify", "method": "clarify.request", "args": {"question": "Który raport?"}},
])
def test_valid_uncertain_decisions_do_not_use_cloud(overrides):
    local = Model(model_decision(**overrides))
    cloud = Model(AssertionError("Clarification must not trigger fallback"))
    decision = IntentParser(local, fallback=cloud).parse("Niejasne polecenie")
    with pytest.raises(Clarification):
        decision.check_ready()
    assert len(local.calls) == 1
    assert cloud.calls == []


def test_model_write_decision_still_requires_confirmation(bot, client):
    send(bot, "Chcę obserwować PKO BP", intent_parser=IntentParser(Model(model_decision(
        intent="write", method="watchlist.add", args={"instrument_query": "PKO BP"},
        requires_confirmation=False,
    ))))
    assert bot[2].pending is not None
    assert client.get("/watchlist").json()["total"] == 0
    confirm(bot)
    assert client.get("/watchlist/PKO").status_code == 200


@pytest.mark.parametrize("args,missing_fields", [
    ({}, []),
    ({"instrument_query": "PKO"}, []),
    ({"instrument_query": "PKO", "quantity": 5, "avg_price": 51.2}, ["args.quantity"]),
])
def test_model_write_missing_data_clarifies_without_cloud(bot, client, args, missing_fields):
    cloud = Model(AssertionError("Missing data must not trigger fallback"))
    send(bot, "Chcę zarejestrować zakup", intent_parser=IntentParser(
        Model(model_decision(
            intent="write", method="portfolio.add", args=args, missing_fields=missing_fields,
        )), fallback=cloud,
    ))
    assert bot[2].pending is None
    assert bot[1].markups[-1] is None
    assert "Brakuje" in bot[1].messages[-1][1]
    assert active_positions(client) == []
    assert cloud.calls == []


def test_model_portfolio_decision_can_use_verified_catalog_currency(bot):
    send(bot, "Zarejestruj zakup PKO", intent_parser=IntentParser(Model(model_decision(
        intent="write", method="portfolio.add",
        args={
            "instrument_query": "PKO", "quantity": 5, "avg_price": 51.2,
            "broker": "MBANK", "account_type": "STANDARD",
        },
        missing_fields=["args.currency"],
    ))))
    assert bot[2].pending.plan.actions[0].currency == "PLN"


@pytest.fixture
def bot(client, monkeypatch):
    monkeypatch.delenv("TELEGRAM_INTENT_LLM_ENABLED", raising=False)
    monkeypatch.delenv("TELEGRAM_INTENT_LLM_ENGINE", raising=False)
    monkeypatch.setattr("telegram_bot.GeminiIntentLLM", lambda: Model(ServiceError("fixture cloud disabled")))
    monkeypatch.setattr(
        "telegram_bot.web_search_factory",
        lambda: pytest.fail("Unexpected live web search in test"),
    )
    monkeypatch.setitem(app.dependency_overrides, get_price_provider, lambda: None)
    for instrument in CATALOG:
        assert client.post("/instruments", json={
            **instrument, "asset_type": "STOCK",
        }).status_code == 201
    return BackendClient("http://backend", client), FakeTelegram(), Confirmations()


def send(bot, text, **kwargs):
    backend, telegram, confirmations = bot
    handle_message(telegram_message(text), 42, backend, telegram, confirmations, **kwargs)


def ledger_positions(client):
    return client.get("/portfolio-ledger/summary").json()["positions"]


def active_positions(client, symbol=None):
    return [
        position for position in ledger_positions(client)
        if Decimal(position["quantity"]) > 0
        and (symbol is None or position["symbol"] == symbol)
    ]


def add_ledger_trade(
    client, symbol, quantity, unit_price, *, currency="PLN", broker="MBANK",
    account_type="STANDARD", event_type="BUY",
):
    response = client.post("/portfolio-ledger/events", json={
        "event_type": event_type, "symbol": symbol, "broker": broker,
        "account_type": account_type, "quantity": str(quantity),
        "unit_price": str(unit_price), "currency": currency,
        "fx_rate_to_base": "1" if currency == "PLN" else "4.3",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    })
    assert response.status_code == 201, response.text
    return response.json()


def add_fx_rate(session_factory, currency="EUR", rate="4.3"):
    from models import PriceHistory

    timestamp = datetime(2026, 11, 10)
    with session_factory() as session:
        session.add(PriceHistory(
            symbol=f"{currency}/PLN", price=rate, currency="PLN",
            timestamp=timestamp, fetched_at=timestamp, source="test",
        ))
        session.commit()


@pytest.mark.parametrize("text", ["Daily stooxx banks", "daily stoxx banks", "daily X7PS.MI"])
@pytest.mark.parametrize("local_failure", [False, True])
def test_daily_instrument_name_resolves_portfolio_ticker_with_llm(bot, client, monkeypatch, text, local_failure):
    assert client.post("/instruments", json={
        "symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Optimised Banks UCITS ETF Acc",
        "asset_type": "ETF", "currency": "EUR",
    }).status_code == 201
    add_ledger_trade(client, "X7PS.MI", "3.8813", "241.7000", currency="EUR")
    selections = []
    monkeypatch.setattr(
        "telegram_bot._run_daily_briefing",
        lambda send_message, *, selection=None: selections.append(selection),
    )
    model = Model(ServiceError("Local unavailable", "timeout") if local_failure else '{"symbol":"X7PS.MI"}')
    cloud = Model('{"symbol":"X7PS.MI"}')
    send(bot, text, intent_parser=IntentParser(model, fallback=cloud))
    assert selections == ["X7PS.MI"]
    assert len(model.calls) == (0 if text == "daily X7PS.MI" else 1)
    assert len(cloud.calls) == (1 if local_failure and text != "daily X7PS.MI" else 0)
    if model.calls:
        source = json.loads(model.calls[0][0])
        assert source["query"] == text.split(maxsplit=1)[1]
        assert source["instruments"] == [{
            "symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Optimised Banks UCITS ETF Acc",
        }]
    assert bot[2].pending is None
    position, = active_positions(client, "X7PS.MI")
    assert Decimal(position["quantity"]) == Decimal("3.8813")


@pytest.mark.parametrize("query", [
    "X7PS", "x7ps.mi",
    "Invesco STOXX Europe 600 Optimised Banks UCITS ETF Acc",
])
def test_daily_resolver_joins_catalog_names_to_tracked_symbols(query):
    catalog = [{
        "symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Optimised Banks UCITS ETF Acc",
    }]
    assert resolve_daily_instrument(query, catalog, [], [{"symbol": "X7PS.MI", "name": None}]) == "X7PS.MI"
    assert resolve_daily_instrument(query, catalog, [{"symbol": "X7PS.MI"}], []) == "X7PS.MI"


@pytest.mark.parametrize("query", ["X7PS", "Invesco STOXX Europe 600 Optimised Banks"])
def test_daily_resolver_rejects_multiple_candidates(query):
    catalog = [
        {"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Optimised Banks"},
        {"symbol": "X7PS.DE", "name": "Invesco STOXX Europe 600 Optimised Banks"},
    ]
    with pytest.raises(Clarification, match=r"X7PS.DE, X7PS.MI"):
        resolve_daily_instrument(query, catalog, [], catalog)


@pytest.mark.parametrize("query", ["unknown fund", "stoxx energy", "stooxx", " "])
def test_daily_resolver_does_not_guess_unmatched_names(query):
    catalog = [{"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Optimised Banks"}]
    with pytest.raises(Clarification):
        resolve_daily_instrument(query, catalog, [], catalog)


@pytest.mark.parametrize("answer", [
    ServiceError("Timeout", "timeout"), "not JSON", "[]", '{"symbol":null}',
    '{"symbol":"INVENTED"}', '{"symbol":["X7PS.MI"]}',
    '{"symbol":"X7PS.MI","extra":true}',
])
def test_daily_instrument_resolution_falls_back_to_cloud(answer, caplog):
    catalog = [{"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Banks"}]
    local = Model(answer)
    cloud = Model('{"symbol":"X7PS.MI"}')
    assert resolve_daily_instrument(
        "stooxx banks", catalog, [], catalog, llm=local, fallback=cloud,
    ) == "X7PS.MI"
    assert len(local.calls) == len(cloud.calls) == 1
    assert local.calls == cloud.calls
    assert "instrument_resolution" in caplog.text


@pytest.mark.parametrize("query", ["STOXX Banks", "banks", "europejskie banki", "stooxx banks"])
def test_daily_partial_and_semantic_names_use_model(query):
    catalog = [{"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Banks"}]
    model = Model('{"symbol":"X7PS.MI"}')
    cloud = Model(AssertionError("Successful local match must not call cloud"))
    assert resolve_daily_instrument(query, catalog, [], catalog, llm=model, fallback=cloud) == "X7PS.MI"
    assert len(model.calls) == 1
    assert cloud.calls == []


def test_daily_instrument_resolution_rejects_both_invalid_model_answers():
    catalog = [{"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Banks"}]
    local = Model('{"symbol":"INVENTED"}')
    cloud = Model('{"symbol":null}')
    with pytest.raises(Clarification):
        resolve_daily_instrument("banks", catalog, [], catalog, llm=local, fallback=cloud)
    assert len(local.calls) == len(cloud.calls) == 1


def test_daily_instrument_resolution_does_not_accept_local_passthrough():
    catalog = [{"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Banks"}]
    local = Model('{"symbol":"X7PS.MI"}')
    local.last_response_from_model = False
    local.last_error = ServiceError("Local unavailable", "timeout")
    cloud = Model('{"symbol":"X7PS.MI"}')
    assert resolve_daily_instrument("banks", catalog, [], catalog, llm=local, fallback=cloud) == "X7PS.MI"
    assert len(local.calls) == len(cloud.calls) == 1


def test_daily_resolver_ignores_untracked_names_but_preserves_explicit_catalog_ticker():
    catalog = [{"symbol": "X7PS.MI", "name": "Invesco STOXX Europe 600 Optimised Banks"}]
    with pytest.raises(Clarification):
        resolve_daily_instrument("stoxx banks", catalog, [], [])
    assert resolve_daily_instrument("x7ps.mi", catalog, [], []) == "X7PS.MI"


@pytest.mark.parametrize("text", ["daily unknown fund", "daily stooxx banks"])
def test_daily_unmatched_name_does_not_start_briefing_or_search(bot, monkeypatch, text):
    monkeypatch.setattr(
        "telegram_bot._run_daily_briefing", lambda *args, **kwargs: pytest.fail("Unexpected briefing"),
    )
    model = Model(AssertionError("Unknown daily names must not call an LLM"))
    send(bot, text, intent_parser=IntentParser(model))
    assert "Podaj dokładny ticker" in bot[1].messages[-1][1]
    assert model.calls == []
    assert bot[2].pending is None


def test_model_daily_name_resolves_tracked_instrument_before_briefing(bot, client, monkeypatch):
    assert client.post("/watchlist", json={"symbol": "PKO"}).status_code == 201
    selections = []
    monkeypatch.setattr(
        "telegram_bot._run_daily_briefing",
        lambda send_message, *, selection=None: selections.append(selection),
    )
    model = Model(model_decision(method="daily.run", args={"instrument_query": "PKO BP"}))
    send(bot, "Przygotuj briefing dla PKO BP", intent_parser=IntentParser(model))
    assert selections == ["PKO"]
    assert len(model.calls) == 1


def confirm(bot, decision="confirm"):
    backend, telegram, confirmations = bot
    pending = confirmations.pending
    handle_callback(callback_for(pending, decision), 42, backend, telegram, confirmations)
    return pending


@pytest.mark.parametrize("text,query", [
    ("dodaj mi bending spoons do watcha", "bending spoons"),
    ("dodaj pko do watchlisty", "pko"),
])
def test_successful_watchlist_parse(text, query):
    plan = IntentParser().parse(text)
    assert plan.confidence == 1
    assert plan.needs_confirmation is True
    assert plan.actions[0].type == "watchlist_add"
    assert plan.actions[0].instrument_query == query
    assert plan.actions[0].symbol is None


@pytest.mark.parametrize("text", [
    "usun z watchlisty BSP",
    "usuń z watchlisty BSP",
    "zdejmij z watcha BSP",
    "  USUN  Z  WATCHLISTY  BSP  ",
])
def test_watchlist_remove_accepts_symbol_last_without_calling_model(text):
    model = Model(AssertionError("Deterministic removal must not call the intent model"))
    plan = IntentParser(model).parse(text)
    assert plan.actions[0].type == "watchlist_remove"
    assert plan.actions[0].instrument_query == "BSP"
    assert plan.needs_confirmation is True
    assert model.calls == []


def test_intent_prompt_is_compact_and_keeps_validated_output_contract():
    model = Model(model_plan())
    IntentParser(model).parse("prosze obserwowac PKO")
    prompt = model.calls[0][1]
    assert len(prompt) < 2000
    assert '"$defs"' not in prompt
    assert "Omit symbol" in prompt
    assert "never invent" in prompt
    assert "actions[0].quantity" in prompt
    example = IntentDecision.model_validate_json(prompt.split("Output: ", 1)[1])
    assert example.requires_confirmation is False
    assert example.method == "portfolio.list"
    assert all(method in prompt for method in CONFIRMATION_POLICY if method != "instrument.create")


def test_multi_action_parse_and_missing_fields():
    plan = IntentParser().parse("zdejmij bending spoons z watch i dodaj do portfela")
    assert [action.type for action in plan.actions] == ["watchlist_remove", "portfolio_add"]
    assert plan.actions[1].quantity is None
    assert "actions[1].quantity" in plan.missing_fields
    assert all(action.instrument_query == "bending spoons" for action in plan.actions)


def test_natural_watchlist_add_requires_confirmation_and_is_single_use(bot, client):
    send(bot, "dodaj mi PKO BP do watcha")
    assert client.get("/watchlist").json()["total"] == 0
    assert "Dodaj do watchlisty: PKO" in bot[1].messages[-1][1]
    pending = confirm(bot)
    assert client.get("/watchlist/PKO").status_code == 200
    handle_callback(callback_for(pending), 42, bot[0], bot[1], bot[2])
    assert client.get("/watchlist").json()["total"] == 1
    assert "już obsłużona" in bot[1].callbacks[-1][1]


def test_missing_portfolio_fields_asks_followup_without_removing_source(bot, client):
    client.post("/watchlist", json={"symbol": "PKO"})
    send(bot, "zdejmij PKO z watch i dodaj do portfela")
    assert bot[2].pending is None
    assert "quantity" in bot[1].messages[-1][1]
    assert "avg_price" in bot[1].messages[-1][1]
    assert client.get("/watchlist/PKO").status_code == 200
    assert active_positions(client) == []

    send(bot, "zdejmij PKO z watch i dodaj do portfela 5 sztuk po 51,20 PLN MBANK STANDARD")
    assert bot[2].pending is not None
    assert active_positions(client) == []
    assert bot[1].messages[-1][1].index("Zarejestruj BUY") < bot[1].messages[-1][1].index("Usuń")
    confirm(bot)
    assert client.get("/watchlist").json()["total"] == 0
    position, = active_positions(client, "PKO")
    assert Decimal(position["quantity"]) == Decimal("5")


def test_polish_purchase_extracts_decimal_and_uses_catalog_currency(bot, client):
    plan = deterministic_plan("kupiłem 5 akcji pko po 51,20")
    assert plan.actions[0].quantity == Decimal("5")
    assert plan.actions[0].avg_price == Decimal("51.20")
    assert plan.actions[0].currency is None
    send(bot, "kupiłem 5 akcji pko po 51,20 MBANK STANDARD")
    assert "51.20 PLN" in bot[1].messages[-1][1]
    confirm(bot)
    holding, = client.get("/portfolio-ledger/summary").json()["positions"]
    assert holding["quantity"] == "5.00000000"
    assert holding["cost_basis_base"] == "256.00"
    assert holding["broker"] == "MBANK"
    assert holding["currency"] == "PLN"


def test_sale_and_target_quantity_change_parse_as_transaction_actions():
    sale = deterministic_plan("sprzedałem 2 akcje PKO po 52,30 PLN")
    change = deterministic_plan("zmień ilość PKO w portfolio na 8 akcji po 53 PLN")

    assert sale.actions[0].type == "portfolio_remove"
    assert sale.actions[0].quantity == Decimal("2")
    assert sale.actions[0].avg_price == Decimal("52.30")
    assert change.actions[0].type == "portfolio_change"
    assert change.actions[0].quantity is None
    assert change.actions[0].target_quantity == Decimal("8")
    assert change.actions[0].avg_price == Decimal("53")


@pytest.mark.parametrize("text,quantity", [
    ("sprzedałem dzis xeon.de po 150.801", None),
    ("sprzedałem dzis ilość 5.0827 xeon.de po 150.801", Decimal("5.0827")),
    ("sprzedałem dzis ilość 5.0827 xeon.de po 150.801 broker xtb account_type ike", Decimal("5.0827")),
])
def test_sale_wording_proposes_verified_account_and_quantity(bot, client, session_factory, text, quantity):
    assert client.post("/instruments", json={
        "symbol": "XEON.DE", "name": "XEON", "asset_type": "ETF", "currency": "EUR",
    }).status_code == 201
    add_ledger_trade(client, "XEON.DE", "5.0827", "100", currency="EUR",
                     broker="XTB", account_type="IKE")
    add_fx_rate(session_factory)

    send(bot, text)
    action = bot[2].pending.plan.actions[0]
    assert action.quantity == (quantity or Decimal("5.0827"))
    assert (action.broker, action.account_type, action.currency) == ("XTB", "IKE", "EUR")
    assert action.trade_date == warsaw_today()
    assert "XTB/IKE" in bot[1].messages[-1][1]
    assert action.trade_date.isoformat() in bot[1].messages[-1][1]
    assert ("cała pozycja" in bot[1].messages[-1][1]) == (quantity is None)
    confirm(bot)
    events = client.get("/portfolio-ledger/events?symbol=XEON.DE").json()["items"]
    assert len(events) == 2
    assert events[-1]["event_type"] == "SELL"
    assert datetime.fromisoformat(events[-1]["occurred_at"].replace("Z", "+00:00")).astimezone(WARSAW).date() == action.trade_date


def test_model_sale_missing_quantity_and_account_uses_position(bot, client):
    add_ledger_trade(client, "PKO", "5", "50")
    send(bot, "Sprzedałem PKO", intent_parser=IntentParser(Model(model_decision(
        intent="write", method="portfolio.remove",
        args={"instrument_query": "PKO", "avg_price": 52},
        missing_fields=["args.quantity", "args.broker", "args.account_type", "args.currency"],
    ))))
    action = bot[2].pending.plan.actions[0]
    assert (action.quantity, action.broker, action.account_type) == (Decimal("5"), "MBANK", "STANDARD")


def test_historical_sale_uses_balance_and_date_at_that_time(bot, client):
    yesterday = warsaw_today() - timedelta(days=1)
    earlier = datetime.combine(yesterday - timedelta(days=1), datetime.min.time(), WARSAW)
    for when, amount in [(earlier, "5"), (datetime.now(timezone.utc), "2")]:
        response = client.post("/portfolio-ledger/events", json={
            "event_type": "BUY", "symbol": "PKO", "broker": "MBANK",
            "account_type": "STANDARD", "quantity": amount, "unit_price": "50",
            "currency": "PLN", "fx_rate_to_base": "1", "occurred_at": when.isoformat(),
        })
        assert response.status_code == 201
    send(bot, "sprzedałem wczoraj PKO po 52")
    action = bot[2].pending.plan.actions[0]
    assert action.quantity == Decimal("5")
    assert action.trade_date == yesterday
    confirm(bot)
    events = client.get("/portfolio-ledger/events?symbol=PKO").json()["items"]
    sale = next(event for event in events if event["event_type"] == "SELL")
    assert datetime.fromisoformat(sale["occurred_at"].replace("Z", "+00:00")).astimezone(WARSAW).date() == yesterday
    assert Decimal(active_positions(client, "PKO")[0]["quantity"]) == Decimal("2")


def test_ambiguous_sale_requires_account_selection(bot, client):
    add_ledger_trade(client, "PKO", "5", "50")
    add_ledger_trade(client, "PKO", "3", "50", broker="XTB", account_type="IKE")
    send(bot, "sprzedałem dzis PKO po 52")
    assert bot[2].pending is None
    assert "kilku rachunkach" in bot[1].messages[-1][1]


def test_full_sale_rechecks_balance_before_confirmation(bot, client):
    add_ledger_trade(client, "PKO", "5", "50")
    send(bot, "sprzedałem dzis PKO po 52")
    add_ledger_trade(client, "PKO", "2", "50")
    confirm(bot)
    assert "Dane planu zmieniły się" in bot[1].messages[-1][1]
    assert Decimal(active_positions(client, "PKO")[0]["quantity"]) == Decimal("7")


@pytest.mark.parametrize("text", [
    "sprzedałem 2099-01-01 PKO po 52",
    "sprzedałem 2026-99-99 PKO po 52",
])
def test_invalid_or_future_sale_date_does_not_propose(bot, text):
    send(bot, text)
    assert bot[2].pending is None
    assert "data" in bot[1].messages[-1][1].lower()


@pytest.mark.parametrize("prior_quote", [True, False])
def test_historical_foreign_sale_uses_prior_fx_quote(bot, client, session_factory, prior_quote):
    from models import PriceHistory

    yesterday = warsaw_today() - timedelta(days=1)
    earlier = datetime.combine(yesterday - timedelta(days=2), datetime.min.time(), WARSAW)
    response = client.post("/portfolio-ledger/events", json={
        "event_type": "BUY", "symbol": "TEST", "broker": "XTB",
        "account_type": "IKE", "quantity": "5", "unit_price": "100",
        "currency": "EUR", "fx_rate_to_base": "4.1", "occurred_at": earlier.isoformat(),
    })
    assert response.status_code == 201
    with session_factory() as session:
        quotes = [(warsaw_today(), "4.9")]
        if prior_quote:
            quotes.append((yesterday - timedelta(days=1), "4.2"))
        for day, rate in quotes:
            timestamp = datetime.combine(day, datetime.min.time())
            session.add(PriceHistory(
                symbol="EUR/PLN", price=rate, currency="PLN",
                timestamp=timestamp, fetched_at=timestamp, source="test",
            ))
        session.commit()
    send(bot, "sprzedałem wczoraj TEST po 150")
    confirm(bot)
    events = client.get("/portfolio-ledger/events?symbol=TEST").json()["items"]
    sales = [event for event in events if event["event_type"] == "SELL"]
    if prior_quote:
        assert Decimal(sales[0]["fx_rate_to_base"]) == Decimal("4.2")
    else:
        assert not sales
        assert "Brak kursu" in bot[1].messages[-1][1]


@pytest.mark.parametrize("format", ["%Y-%m-%d", "%d.%m.%Y"])
def test_explicit_sale_date_is_parsed(format):
    day = warsaw_today() - timedelta(days=4)
    plan = deterministic_plan(f"sprzedałem {day.strftime(format)} PKO po 52")
    assert plan.actions[0].trade_date == day


@pytest.mark.parametrize("text", [
    "dodaj PZU do portfolio 144 akcje po 51.70 MBANK STANDARD",
    "dodaj PZU do portfela 144 akcji po 51,70 MBANK STANDARD",
    "dodaj 144 akcje PZU po 51.70 MBANK STANDARD do portfolio",
])
def test_portfolio_wording_proposes_then_persists_real_holding(bot, client, session_factory, text):
    assert client.post("/instruments", json={
        "symbol": "PZU.WA", "name": "PZU", "asset_type": "STOCK", "currency": "PLN",
    }).status_code == 201
    send(bot, text)
    assert bot[2].pending is not None
    action = bot[2].pending.plan.actions[0]
    assert action.symbol == "PZU.WA"
    assert action.quantity == Decimal("144")
    assert action.avg_price == Decimal("51.70")
    assert action.currency == "PLN"
    assert not active_positions(client, "PZU.WA")
    confirm(bot)
    holding, = active_positions(client, "PZU.WA")
    assert Decimal(holding["quantity"]) == Decimal("144")
    assert Decimal(holding["cost_basis_base"]) == Decimal("7444.8")
    assert holding["broker"] == "MBANK"
    send(bot, "/portfolio")
    answer = bot[1].messages[-1][1]
    assert "PZU.WA" in answer and "144,0000" in answer and "7 444,80" in answer
    with session_factory() as session:
        targets = inspect_targets(session, selection="portfolio")
    assert [(target["symbol"], target["reasons"]) for target in targets] == [
        ("PZU.WA", ["portfolio"]),
    ]


def test_fractional_holding_requires_confirmation_and_preserves_four_places(bot, client):
    send(bot, "dodaj PKO do portfela 0,1234 sztuki po 51,2345 PLN MBANK STANDARD")
    assert bot[2].pending is not None
    assert not active_positions(client, "PKO")
    confirm(bot)
    holding, = active_positions(client, "PKO")
    assert Decimal(holding["quantity"]) == Decimal("0.1234")
    assert Decimal(holding["cost_basis_base"]) == Decimal("6.32")
    send(bot, "/portfolio")
    answer = bot[1].messages[-1][1]
    assert "0,1234" in answer and "6,32" in answer


def test_portfolio_without_details_requests_missing_values(bot, client):
    assert client.post("/instruments", json={
        "symbol": "PZU.WA", "name": "PZU", "asset_type": "STOCK", "currency": "PLN",
    }).status_code == 201
    send(bot, "dodaj PZU do portfolio")
    assert bot[2].pending is None
    assert "quantity" in bot[1].messages[-1][1]
    assert "avg_price" in bot[1].messages[-1][1]
    assert not active_positions(client, "PZU.WA")


def test_unknown_portfolio_instrument_uses_grounded_search_and_confirmation(bot, client):
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": "PZU.WA", "name": "Powszechny Zakład Ubezpieczeń SA",
        "asset_type": "STOCK", "currency": "PLN", "exchange": "GPW",
    }))
    send(bot, "dodaj PZU do portfolio 144 akcje po 51.70 MBANK STANDARD", web_search=search)

    assert len(search.calls) == 1
    assert search.purpose == "instrument_lookup"
    assert "PZU" in search.calls[0]
    assert "JSON object" in search.instructions
    assert "PZU.WA" in bot[1].messages[-1][1]
    assert "https://www.pzu.pl/relacje-inwestorskie" in bot[1].messages[-1][1]
    assert "Po akceptacji zarejestruję instrument" in bot[1].messages[-1][1]
    assert client.get("/instruments/PZU.WA").status_code == 404
    assert not active_positions(client, "PZU.WA")

    confirm(bot)
    instrument = client.get("/instruments/PZU.WA").json()
    holding, = active_positions(client, "PZU.WA")
    assert instrument["name"] == "Powszechny Zakład Ubezpieczeń SA"
    assert Decimal(holding["quantity"]) == Decimal("144")
    assert Decimal(holding["cost_basis_base"]) == Decimal("7444.8")


def test_search_confirmed_portfolio_candidate_does_not_require_price_provider(
    bot, client, session_factory, monkeypatch,
):
    from prices.providers import SymbolNotFoundError
    from prices.router import PriceProviderRouter

    class UnsupportedProvider:
        def get_daily_quote(self, symbol):
            raise SymbolNotFoundError(f"unsupported: {symbol}")

    router = PriceProviderRouter({
        "yfinance": UnsupportedProvider(), "stooq": UnsupportedProvider(),
    }, max_retries=0)
    add_fx_rate(session_factory)
    monkeypatch.setitem(
        app.dependency_overrides, get_price_provider, lambda: router,
    )
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": "X7PS.DE",
        "name": "Invesco STOXX Europe 600 Optimised Banks UCITS ETF",
        "asset_type": "ETF", "currency": "EUR", "exchange": "XETRA",
    }))
    model = Model(model_plan(actions=[{
        "type": "portfolio_add", "instrument_query": "X7PS.DE",
        "quantity": "3.8813", "avg_price": "241.70", "currency": "EUR",
        "broker": "MBANK", "account_type": "STANDARD",
    }]))
    send(
        bot,
        "dodaj do portfolio X7PS.DE STOXX Europe 600 Optim Banks ilość 3.8813 "
        "po cenie 241.70 EUR MBANK STANDARD",
        llm=model, web_search=search,
    )

    assert bot[2].pending.catalog_instrument.symbol == "X7PS.DE"
    assert client.get("/instruments/X7PS.DE").status_code == 404
    confirm(bot)

    instrument = client.get("/instruments/X7PS.DE").json()
    holding, = active_positions(client, "X7PS.DE")
    assert instrument["currency"] == "EUR"
    assert Decimal(holding["quantity"]) == Decimal("3.8813")
    assert Decimal(holding["cost_basis_base"]) == Decimal("4033.87")
    assert holding["currency"] == "EUR"


@pytest.mark.parametrize("symbol,exchange", [("7XPS.DE", "XETRA"), ("BSP", "OTHER")])
@pytest.mark.parametrize("template", ["/watch {}", "dodaj {} do watcha"])
def test_watchlist_add_registers_search_mapping_before_daily(bot, client, session_factory, symbol, exchange, template):
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": symbol, "name": "Test ETF",
        "asset_type": "ETF", "currency": "EUR", "exchange": exchange,
    }))
    send(bot, template.format(symbol.lower()), web_search=search)
    assert len(search.calls) == 1
    assert bot[2].pending.catalog_instrument.symbol == symbol
    assert client.get(f"/instruments/{symbol}").status_code == 404
    assert client.get(f"/watchlist/{symbol}").status_code == 404
    confirm(bot)
    instrument = client.get(f"/instruments/{symbol}").json()
    assert instrument["asset_type"] == "ETF"
    assert instrument["currency"] == "EUR"
    assert client.get(f"/watchlist/{symbol}").status_code == 200
    with session_factory() as session:
        expected = [{
            "symbol": symbol, "reasons": ["watchlist"],
            "instrument_id": instrument["id"],
        }]
        assert inspect_targets(session, selection=symbol.lower()) == expected
        assert inspect_targets(session, selection="watchlist") == expected


@pytest.mark.parametrize("candidate,exchange", [
    ("2B77", "XETRA"), ("2B77", "Deutsche Boerse Xetra"), ("2B77.DE", "XETRA"),
])
def test_xetra_search_candidate_registers_without_provider_quote(
    bot, client, session_factory, monkeypatch, candidate, exchange,
):
    from prices.router import PriceProviderRouter

    class Provider:
        def __init__(self):
            self.symbols = []

        def get_daily_quote(self, symbol):
            self.symbols.append(symbol)
            assert symbol == "2B77.DE"
            return SimpleNamespace(currency="EUR")

    provider = Provider()
    add_fx_rate(session_factory)
    monkeypatch.setattr(PriceProviderRouter, "get_daily_quote", provider.get_daily_quote)
    monkeypatch.setitem(
        app.dependency_overrides, get_price_provider, lambda: PriceProviderRouter({}),
    )
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": candidate, "name": "iShares Ageing Population UCITS ETF",
        "asset_type": "ETF", "currency": "EUR", "exchange": exchange,
    }))
    model = Model(model_plan(actions=[{
        "type": "portfolio_add", "instrument_query": "ageging populayion 2b77.de",
        "quantity": "234.4352", "avg_price": "9.1410", "currency": "EUR",
        "broker": "MBANK", "account_type": "STANDARD",
    }]))
    send(
        bot, "Dodaj do portfolio etf ageging populayion 2b77.de wolumen 234.4352 po cenie 9.1410 euro MBANK STANDARD",
        llm=model, web_search=search,
    )
    assert bot[2].pending.catalog_instrument.symbol == "2B77.DE"
    assert not active_positions(client, "2B77.DE")
    confirm(bot)
    assert provider.symbols == []
    holding, = active_positions(client, "2B77.DE")
    assert Decimal(holding["quantity"]) == Decimal("234.4352")
    assert Decimal(holding["cost_basis_base"]) == Decimal("9214.78")
    assert holding["currency"] == "EUR"


@pytest.mark.parametrize("candidate,exchange,expected", [
    ("UKTEST", "LSE", "UKTEST.L"),
    ("UKTEST", "XLON", "UKTEST.L"),
    ("UKTEST", "London Stock Exchange", "UKTEST.L"),
    ("UKTEST.L", "LSE", "UKTEST.L"),
    ("UKTEST.DE", "LSE", "UKTEST.DE"),
])
@pytest.mark.parametrize("currency", ["GBP", "USD"])
def test_london_search_candidate_preserves_listing_currency_and_existing_suffix(
    bot, client, candidate, exchange, expected, currency,
):
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": candidate, "name": "Example Listed Fund",
        "asset_type": "ETF", "currency": currency, "exchange": exchange,
    }))
    send(bot, f"/watch {expected}", web_search=search)
    assert bot[2].pending.catalog_instrument.symbol == expected
    assert bot[2].pending.catalog_instrument.currency == currency
    assert client.get(f"/instruments/{expected}").status_code == 404
    assert client.get(f"/watchlist/{expected}").status_code == 404
    confirm(bot)
    instrument = client.get(f"/instruments/{expected}").json()
    assert instrument["currency"] == currency
    assert client.get(f"/watchlist/{expected}").status_code == 200


def test_cancelled_watch_mapping_does_not_create_catalog_or_watchlist_entry(bot, client):
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": "7XPS.DE", "name": "Test ETF",
        "asset_type": "ETF", "currency": "EUR", "exchange": "XETRA",
    }))
    send(bot, "/watch 7xps.de", web_search=search)
    confirm(bot, "cancel")
    assert client.get("/instruments/7XPS.DE").status_code == 404
    assert client.get("/watchlist/7XPS.DE").status_code == 404


def test_unknown_instrument_without_grounding_can_be_reviewed_before_write(bot, client):
    search = InstrumentSearch(json.dumps({
        "confidence": 1, "symbol": "PZU", "name": "Powszechny Zakład Ubezpieczeń S.A.",
        "asset_type": "STOCK", "currency": "PLN", "exchange": "WSE",
    }))
    search.last_response_metadata = {"grounding": {"queries": 0, "chunks": 0}, "sources": []}
    send(bot, "dodaj PZU do portfolio 144 akcje po 51.70 MBANK STANDARD", web_search=search)

    assert bot[2].pending is not None
    assert bot[2].pending.plan.actions[0].symbol == "PZU.WA"
    assert "Brak linków z Search" in bot[1].messages[-1][1]
    assert client.get("/instruments/PZU.WA").status_code == 404
    assert not active_positions(client, "PZU.WA")
    confirm(bot)
    assert client.get("/instruments/PZU.WA").json()["currency"] == "PLN"
    holding, = active_positions(client, "PZU.WA")
    assert Decimal(holding["quantity"]) == Decimal("144")


def test_low_confidence_search_candidate_is_rejected(bot, client):
    search = InstrumentSearch(json.dumps({
        "confidence": 0.4, "symbol": "PZU.WA", "name": "PZU", "asset_type": "STOCK",
        "currency": "PLN", "exchange": "GPW",
    }))
    send(bot, "dodaj PZU do portfolio 144 akcje po 51.70 MBANK STANDARD", web_search=search)
    assert bot[2].pending is None
    assert "nie potwierdziły wystarczająco tickera" in bot[1].messages[-1][1]
    assert client.get("/instruments/PZU.WA").status_code == 404
    assert not active_positions(client, "PZU.WA")


def test_cancelled_search_suggestion_does_not_register_instrument(bot, client):
    search = InstrumentSearch(json.dumps({
        "confidence": 0.99, "symbol": "PZU.WA", "name": "Powszechny Zakład Ubezpieczeń SA",
        "asset_type": "STOCK", "currency": "PLN", "exchange": "GPW",
    }))
    send(bot, "dodaj PZU do portfolio 144 akcje po 51.70 MBANK STANDARD", web_search=search)
    confirm(bot, "cancel")
    assert client.get("/instruments/PZU.WA").status_code == 404
    assert not active_positions(client, "PZU.WA")


@pytest.mark.parametrize("text", ["portfolio", "health", "dowolne polecenie"])
def test_every_non_slash_message_reaches_interpreter(bot, text):
    calls = []

    class Parser:
        def parse(self, message):
            calls.append(message)
            return IntentParser().parse("dodaj PKO do watcha")

    send(bot, text, intent_parser=Parser())
    assert calls == [text]
    assert bot[2].pending is not None


@pytest.mark.parametrize("quantity", ["144", "0"])
def test_ask_mutation_is_rejected_without_calling_model_or_writing(bot, client, monkeypatch, quantity):
    monkeypatch.setattr("telegram_bot._ask_question", lambda *args, **kwargs: pytest.fail("AI called"))
    send(bot, f"/ask dodaj PZU do portfolio {quantity} akcje po 51.70")
    assert "Nic nie zapisano" in bot[1].messages[-1][1]
    assert "bez /ask" in bot[1].messages[-1][1]
    assert bot[2].pending is None
    assert not active_positions(client, "PZU.WA")


def test_explicit_currency_is_not_overwritten(bot, client, session_factory):
    add_fx_rate(session_factory, "USD", "4.0")
    send(bot, "kupiłem 5 akcji TEST po 51,20 USD MBANK STANDARD")
    assert bot[2].pending.plan.actions[0].currency == "USD"
    confirm(bot)
    holding, = active_positions(client, "TEST")
    assert holding["currency"] == "USD"


@pytest.mark.parametrize("raw", [
    "not JSON",
    model_plan(confidence=0.4),
    model_plan(confidence=True),
    model_plan(confidence=1.1),
    model_plan(confidence=float("nan")),
    model_plan(actions=[]),
    model_plan(needs_confirmation=False),
    model_plan(endpoint="/watchlist"),
    model_plan(actions=[{"type": "execute_sql", "instrument_query": "PKO"}]),
    model_plan(actions=[{"type": "portfolio_add", "instrument_query": "PKO",
                         "quantity": True, "avg_price": "1", "currency": "PLN"}]),
    model_plan(actions=[{"type": "portfolio_add", "instrument_query": "PKO",
                         "quantity": "-1", "avg_price": "1"}]),
    model_plan(actions=[{"type": "portfolio_add", "instrument_query": "PKO",
                         "quantity": "5", "avg_price": "NaN"}]),
    model_plan(actions=[{"type": "watchlist_add", "instrument_query": "PKO",
                         "symbol": "../../portfolio"}]),
])
def test_untrusted_model_plans_never_mutate_or_offer_confirmation(bot, client, raw):
    send(bot, "proszę obserwować ten instrument", intent_parser=IntentParser(Model(raw)))
    assert bot[2].pending is None
    assert client.get("/watchlist").json()["total"] == 0
    assert active_positions(client) == []
    assert bot[1].markups[-1] is None


def test_fenced_json_plan_is_normalized_and_still_requires_confirmation(bot, client):
    raw = f"```json\n{model_plan()}\n```"
    send(bot, "proszę obserwować PKO", intent_parser=IntentParser(Model(raw)))

    assert bot[2].pending is not None
    assert client.get("/watchlist").json()["total"] == 0
    confirm(bot)
    assert client.get("/watchlist").json()["total"] == 1


def test_low_confidence_does_not_even_read_backend(bot, monkeypatch):
    monkeypatch.setattr(bot[0], "prepare_action_plan", lambda plan: pytest.fail("Backend called"))
    send(bot, "proszę obserwować PKO", intent_parser=IntentParser(
        Model(model_plan(confidence=0.5)),
    ))
    assert bot[2].pending is None
    assert "pewien" in bot[1].messages[-1][1]


def test_optional_model_only_proposes_and_deterministic_parser_takes_priority(bot, client, monkeypatch):
    model = Model(model_plan())
    monkeypatch.setenv("TELEGRAM_INTENT_LLM_ENABLED", "true")
    send(bot, "proszę obserwować PKO", llm=model)
    assert len(model.calls) == 1
    assert bot[2].pending is not None
    assert client.get("/watchlist").json()["total"] == 0
    send(bot, "dodaj PKO do watcha", llm=model)
    assert len(model.calls) == 1
    confirm(bot)
    assert client.get("/watchlist/PKO").status_code == 200


def test_local_model_is_default_for_unmatched_intent(bot, monkeypatch):
    model = Model(model_plan())
    engines = []
    monkeypatch.setattr(
        "telegram_bot.llm_factory",
        lambda engine=None, **options: engines.append((engine, options)) or model,
    )
    send(bot, "proszę obserwować PKO")
    assert engines == [("ollama", {"json_output": True, "timeout": 60.0})]
    assert len(model.calls) == 1
    assert bot[2].pending is not None


def test_local_model_can_be_disabled_and_failures_fail_closed(bot, client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_INTENT_LLM_ENABLED", "false")
    model = Model(model_plan())
    send(bot, "proszę obserwować PKO", llm=model)
    assert model.calls == []
    assert bot[2].pending is None
    send(bot, "proszę obserwować PKO", intent_parser=IntentParser(
        Model(ServiceError("offline", "connection")),
    ))
    assert "Nic nie zapisano" in bot[1].messages[-1][1]
    assert client.get("/watchlist").json()["total"] == 0


@pytest.mark.parametrize("reply", [
    ServiceError("local timeout", "timeout"),
    "not JSON",
    model_plan(needs_confirmation=False),
])
def test_intent_parser_cloud_fallback_runs_once_for_local_failure(reply):
    local = Model(reply)
    cloud = Model(model_plan())
    plan = IntentParser(local, fallback=cloud).parse("prosze obserwowac PKO")
    assert plan.actions[0].type == "watchlist_add"
    assert len(local.calls) == len(cloud.calls) == 1


def test_intent_parser_cloud_fallback_is_not_used_for_local_success_or_regex():
    local = Model(model_plan())
    cloud = Model(AssertionError("Cloud must not run"))
    parser = IntentParser(local, fallback=cloud)
    parser.parse("prosze obserwowac PKO")
    parser.parse("usun z watchlisty BSP")
    assert len(local.calls) == 1
    assert cloud.calls == []


@pytest.mark.parametrize("local_reply", [ServiceError("fixture timeout", "timeout"), "not JSON"])
def test_cloud_fallback_only_proposes_then_requires_confirmation(bot, client, monkeypatch, local_reply):
    cloud = Model(model_plan())
    monkeypatch.setattr("telegram_bot.GeminiIntentLLM", lambda: cloud)
    send(bot, "prosze obserwowac PKO", llm=Model(local_reply))
    assert len(cloud.calls) == 1
    assert bot[2].pending is not None
    assert client.get("/watchlist").json()["total"] == 0
    confirm(bot)
    assert client.get("/watchlist/PKO").status_code == 200
    assert len(cloud.calls) == 1


def test_uncertain_but_valid_local_intent_requests_clarification_without_cloud(bot, monkeypatch):
    cloud = Model(AssertionError("Ambiguity must not trigger another model"))
    monkeypatch.setattr("telegram_bot.GeminiIntentLLM", lambda: cloud)
    send(bot, "prosze obserwowac PKO", llm=Model(model_plan(confidence=0.4)))
    assert bot[2].pending is None
    assert cloud.calls == []


def test_raw_passthrough_after_model_failure_is_not_accepted(bot):
    model = Model(model_plan())
    model.last_error = ServiceError("model failure", "connection")
    send(bot, "proszę obserwować PKO", intent_parser=IntentParser(model))
    assert bot[2].pending is None


def test_configured_local_fallback_can_supply_a_valid_plan(bot, monkeypatch):
    primary = Model(ServiceError("offline", "connection"))
    fallback = Model(model_plan())
    monkeypatch.setitem(LOCAL_LLM_ENGINES, "primary", lambda: primary)
    monkeypatch.setitem(LOCAL_LLM_ENGINES, "fallback", lambda: fallback)
    monkeypatch.setenv("LOCAL_LLM_FALLBACK", "fallback")
    model = llm_factory("primary")
    send(bot, "proszę obserwować PKO", intent_parser=IntentParser(model))
    assert len(primary.calls) == len(fallback.calls) == 1
    assert bot[2].pending is not None
    assert model.last_response_from_model is True
    assert model.last_error is not None  # /ask still reports the primary failure.


@pytest.mark.parametrize("engine", ["none", "broken"])
def test_configured_passthrough_is_not_a_plan_even_if_input_is_json(bot, monkeypatch, engine):
    monkeypatch.setenv("LOCAL_LLM_FALLBACK", "")
    monkeypatch.setitem(
        LOCAL_LLM_ENGINES, "broken",
        lambda: Model(ServiceError("offline", "connection")),
    )
    model = llm_factory(engine)
    send(bot, model_plan(), intent_parser=IntentParser(model))
    assert model.last_response_from_model is False
    assert bot[2].pending is None


def test_ambiguous_name_requests_symbol_instead_of_guessing(bot, client):
    client.post("/instruments", json={
        "symbol": "OTHER", "name": "Example Company", "asset_type": "STOCK",
    })
    send(bot, "dodaj Example Company do watcha")
    assert bot[2].pending is None
    assert "OTHER, TEST" in bot[1].messages[-1][1]
    assert client.get("/watchlist").json()["total"] == 0


@pytest.mark.parametrize("query,expected", [("Example", "jednoznacznie")])
def test_partial_or_unknown_name_is_never_guessed(bot, client, query, expected):
    send(bot, f"dodaj {query} do watcha")
    assert bot[2].pending is None
    assert expected in bot[1].messages[-1][1]
    assert client.get("/watchlist").json()["total"] == 0


def test_unknown_name_requires_valid_search_candidate(bot, client):
    search = InstrumentSearch("{}")
    search.last_response_metadata = {"grounding": {"queries": 0, "chunks": 0}, "sources": []}
    send(bot, "dodaj bending spoons do watcha", web_search=search)
    assert bot[2].pending is None
    assert "zweryfikować tickera" in bot[1].messages[-1][1]
    assert client.get("/watchlist").json()["total"] == 0


def test_invented_model_symbol_cannot_override_query(bot):
    send(bot, "proszę obserwować PKO", intent_parser=IntentParser(Model(model_plan(
        actions=[{"type": "watchlist_add", "instrument_query": "PKO", "symbol": "TEST"}],
    ))))
    assert bot[2].pending is None
    assert "nie odpowiada" in bot[1].messages[-1][1]


def test_local_legacy_item_can_be_removed_but_not_added_without_catalog(bot, client):
    client.post("/watchlist", json={"symbol": "LEGACY", "name": "Legacy company"})
    send(bot, "dodaj Legacy company do portfela")
    assert bot[2].pending is None
    assert "POST /instruments" in bot[1].messages[-1][1]
    send(bot, "zdejmij Legacy company z watch")
    confirm(bot)
    assert client.get("/watchlist").json()["total"] == 0


@pytest.mark.parametrize("decision", ["cancel", "expired", "unauthorized", "group"])
def test_confirmation_safety(bot, client, monkeypatch, decision):
    send(bot, "dodaj PKO do watcha")
    pending = bot[2].pending
    callback = callback_for(pending, "cancel" if decision == "cancel" else "confirm")
    if decision == "expired":
        monkeypatch.setattr("telegram_bot.time.monotonic", lambda: pending.expires_at + 1)
    elif decision == "unauthorized":
        callback["from"]["id"] = 7
    elif decision == "group":
        callback["message"]["chat"]["type"] = "group"
    handle_callback(callback, 42, bot[0], bot[1], bot[2])
    assert client.get("/watchlist").json()["total"] == 0


def test_revalidation_stops_entire_plan_if_state_changed(bot, client):
    client.post("/watchlist", json={"symbol": "PKO"})
    send(bot, "zdejmij PKO z watch i dodaj do portfela 5 sztuk po 51,20 PLN MBANK STANDARD")
    client.delete("/watchlist/PKO")
    confirm(bot)
    assert active_positions(client) == []
    assert "nieaktualny" in bot[1].messages[-1][1]


def test_new_unclear_request_invalidates_old_buttons(bot, client):
    send(bot, "dodaj PKO do watcha")
    pending = bot[2].pending
    send(bot, "nie wiem")
    handle_callback(callback_for(pending), 42, bot[0], bot[1], bot[2])
    assert client.get("/watchlist").json()["total"] == 0


def test_second_buy_is_appended_to_existing_ledger_position(bot, client):
    send(bot, "kupiłem 5 akcji PKO po 51,20 MBANK STANDARD")
    confirm(bot)
    send(bot, "kupiłem 10 akcji PKO po 50")
    assert bot[2].pending is not None
    confirm(bot)
    holding, = active_positions(client, "PKO")
    assert Decimal(holding["quantity"]) == Decimal("15")
    assert Decimal(holding["cost_basis_base"]) == Decimal("756")


def test_portfolio_sell_appends_event_and_closes_position(bot, client):
    send(bot, "kupiłem 5 akcji PKO po 51,20 MBANK STANDARD")
    confirm(bot)
    send(bot, "zdejmij PKO z portfela po 52 PLN")
    assert "Zarejestruj SELL" in bot[1].messages[-1][1]
    confirm(bot)
    assert active_positions(client, "PKO") == []
    events = client.get("/portfolio-ledger/events", params={"symbol": "PKO"}).json()["items"]
    assert [event["event_type"] for event in events] == ["BUY", "SELL"]
    assert Decimal(events[1]["quantity"]) == Decimal("5")


def test_target_quantity_change_records_only_the_required_sell_delta(bot, client):
    send(bot, "kupiłem 5 akcji PKO po 51,20 MBANK STANDARD")
    confirm(bot)
    send(bot, "zmień ilość PKO w portfolio na 3 akcje po 52 PLN")

    action = bot[2].pending.plan.actions[0]
    assert action.type == "portfolio_remove"
    assert action.quantity == Decimal("2")
    assert action.broker == "MBANK"
    assert action.account_type == "STANDARD"
    confirm(bot)

    events = client.get("/portfolio-ledger/events", params={"symbol": "PKO"}).json()["items"]
    assert [event["event_type"] for event in events] == ["BUY", "SELL"]
    assert [Decimal(event["quantity"]) for event in events] == [Decimal("5"), Decimal("2")]
    position, = active_positions(client, "PKO")
    assert Decimal(position["quantity"]) == Decimal("3")
    assert Decimal(position["cost_basis_base"]) == Decimal("153.60")


def test_portfolio_remove_without_sale_price_asks_instead_of_deleting(bot, client):
    send(bot, "kupiłem 5 akcji PKO po 51,20 MBANK STANDARD")
    confirm(bot)
    send(bot, "usuń PKO z portfela")
    assert bot[2].pending is None
    assert "avg_price" in bot[1].messages[-1][1]
    assert Decimal(active_positions(client, "PKO")[0]["quantity"]) == Decimal("5")
    assert len(client.get("/portfolio-ledger/events", params={"symbol": "PKO"}).json()["items"]) == 1
    assert bot[2].pending is None


def test_failed_destination_never_removes_source_or_retries(bot, client, monkeypatch):
    client.post("/watchlist", json={"symbol": "PKO"})
    send(bot, "zdejmij PKO z watch i dodaj do portfela 5 sztuk po 51,20 PLN MBANK STANDARD")
    original = bot[0]._request
    mutations = []

    def fail(method, path, **kwargs):
        if method != "GET":
            mutations.append((method, path))
            raise BackendError("timeout")
        return original(method, path, **kwargs)

    monkeypatch.setattr(bot[0], "_request", fail)
    pending = confirm(bot)
    handle_callback(callback_for(pending), 42, bot[0], bot[1], bot[2])
    assert mutations == [("POST", "/portfolio-ledger/events")]
    assert client.get("/watchlist/PKO").status_code == 200
    assert active_positions(client) == []
    assert "Plan zatrzymano" in bot[1].messages[-1][1]


def test_model_cannot_hide_missing_financial_fields(bot):
    send(bot, "proszę dodaj PKO do portfela", intent_parser=IntentParser(Model(model_plan(
        actions=[{"type": "portfolio_add", "instrument_query": "PKO"}],
    ))))
    assert bot[2].pending is None
    assert "quantity" in bot[1].messages[-1][1]
    assert "avg_price" in bot[1].messages[-1][1]


def test_missing_catalog_currency_must_be_provided():
    with pytest.raises(Clarification, match="currency"):
        prepare_plan(
            IntentParser().parse("kupiłem 5 akcji PKO po 51,20"),
            [{"symbol": "PKO", "name": "PKO BP", "currency": None}], [], [],
        )


def test_exact_symbol_takes_priority_over_company_name():
    plan = prepare_plan(
        IntentParser().parse("dodaj PKO do watcha"),
        CATALOG + [{"symbol": "OTHER", "name": "PKO", "currency": "EUR"}], [], [],
    )
    assert plan.actions[0].symbol == "PKO"


def test_confirmation_unavailable_blocks_write_after_intent_mapping(bot, client):
    model = Model(model_plan())
    handle_message(
        telegram_message("proszę obserwować PKO"), 42, bot[0], bot[1],
        intent_parser=IntentParser(model),
    )
    assert len(model.calls) == 1
    assert "Potwierdzenia niedostępne" in bot[1].messages[-1][1]
    assert bot[1].markups == [None]
    assert client.get("/watchlist").json()["total"] == 0


@pytest.mark.parametrize("text", ["nie dodawaj PKO do watcha", "kup 5 akcji PKO po 51",
                                 "dodaj PKO do watcha i usuń TEST z portfela", "x" * 1001])
def test_unsupported_or_negated_text_fails_closed(bot, text):
    send(bot, text)
    assert bot[2].pending is None


@pytest.mark.parametrize("user_id,chat_type", [(7, "private"), (42, "group")])
def test_auth_checked_before_intent_parser(bot, user_id, chat_type):
    model = Model(model_plan())
    handle_message(
        telegram_message("proszę obserwować PKO", user_id=user_id, chat_type=chat_type),
        42, *bot, intent_parser=IntentParser(model),
    )
    assert model.calls == []
    assert bot[2].pending is None


def test_unknown_slash_command_never_uses_model(bot):
    model = Model(model_plan())
    send(bot, "/unknown dodaj PKO do watcha", intent_parser=IntentParser(model))
    assert model.calls == []
    assert "Nieznana komenda" in bot[1].messages[-1][1]


def test_legacy_results_command_is_removed():
    telegram = FakeTelegram()
    handle_message(telegram_message("/results"), 42, BackendClient("http://backend"), telegram)
    assert telegram.messages == [(100, "Nieznana komenda. Dostępne: "
                                  + COMMANDS + ".")]


def test_conflicting_actions_are_rejected():
    plan = ActionPlan.model_validate_json(model_plan(actions=[
        {"type": "watchlist_add", "instrument_query": "PKO"},
        {"type": "watchlist_remove", "instrument_query": "PKO"},
    ]))
    with pytest.raises(Clarification, match="Sprzeczne"):
        prepare_plan(plan, CATALOG, [], [])


@pytest.mark.parametrize("timeout", [False, True])
def test_multi_action_failure_reports_completed_steps_and_never_retries(timeout):
    calls = []
    plan = prepare_plan(IntentParser().parse(
        "zdejmij PKO z watch i dodaj do portfela 5 sztuk po 51,20 PLN MBANK STANDARD",
    ), CATALOG, [{"symbol": "PKO"}], [])

    def respond(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(201)
        if timeout:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(503)

    with httpx.Client(base_url="http://backend", transport=httpx.MockTransport(respond)) as client:
        backend = BackendClient("http://backend", client)
        with pytest.raises(BackendError, match="Zakończone kroki: Zarejestruj BUY"):
            backend.execute_action_plan(plan)
    assert calls == [
        ("POST", "/portfolio-ledger/events"), ("DELETE", "/watchlist/PKO"),
    ]


def test_schema_rejects_additional_fields():
    with pytest.raises(ValidationError):
        ActionPlan.model_validate_json(model_plan(actions=[
            {"type": "watchlist_add", "instrument_query": "PKO", "url": "http://example.com"},
        ]))
