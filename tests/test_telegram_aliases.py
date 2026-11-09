import json
import logging

import pytest

from telegram_bot import Confirmations, _read_only_alias, handle_message
from test_telegram_bot import FakeTelegram, telegram_message
from test_telegram_fx import ReportBackend


ALIASES = [
    ("Raport fx", "/fx"),
    ("pokaz raport fx", "/fx"),
    ("Zrob mi daily", "/daily"),
    ("zrob raport dzienny", "/daily"),
    ("wygeneruj raport portfela", "/daily portfolio"),
    ("Quota", "/quota"),
    ("pokaz quota", "/quota"),
    ("stan limitow api", "/quota"),
    ("podsumowanie walut", "/fx"),
    ("wynik tygodnia", "/results"),
    ("wyniki ledgera", "/results-ledger"),
    ("wyniki z ledgera", "/results-ledger"),
    ("wyniki inwestycji z ledgera", "/results-ledger"),
    ("wynik za 365 dni", "/results-365"),
    ("wyniki roczne", "/results-yearly"),
    ("podaj mi daily", "/daily"),
    ("podaj raport dzienny", "/daily"),
    ("podaj ma raport dzienny", "/daily"),
    ("raport dzieny", "/daily"),
    ("pokaz raport watchlisty", "/daily watchlist"),
    ("pokaż raport portfela", "/daily portfolio"),
    ("daily portfolio", "/daily portfolio"),
    ("daily watchlist", "/daily watchlist"),
    ("raport portfela i watchlisty", "/daily"),
    ("raport watchlisty i portfela", "/daily"),
    ("daily obu list", "/daily"),
    ("daily both", "/daily"),
    ("pokaż wpływ kursu", "/fx"),
    ("poka wpływ kursu", "/fx"),
    ("walut", "/fx"),
    ("wpływ walut", "/fx"),
    ("fx", "/fx"),
    ("podaj mi wpływ fx", "/fx"),
    ("daj mi raport ekspozycji na waluty", "/exposure"),
    ("pokaż mi portfel dziś", "/exposure"),
    ("pokaz mi portfel dzisiaj", "/exposure"),
    ("pokaż pozycje", "/exposure"),
    ("podaj wyniki", "/results"),
    ("wyniki tygodniowe", "/results"),
    ("results", "/results"),
    ("pokaz uzycie", "/quota"),
    ("pokaz limity", "/quota"),
    ("pokaza uzycue", "/quota"),
    ("ile zostało limitu", "/quota"),
    ("  POKAŻ   MI  PORTFEL  DZIŚ?! ", "/exposure"),
    ("  PODAJ  RAPORT  DZIENNY! ", "/daily"),
]


def test_alias_routing_audit_keeps_original_query_and_command(caplog):
    query = "  POKAŻ   MI  PORTFEL  DZIŚ?! "
    with caplog.at_level(logging.INFO, logger="eclipsis.ai.routing"):
        handle_message(telegram_message(query), 42, ReportBackend(), FakeTelegram())

    events = [json.loads(record.message) for record in caplog.records
              if record.name == "eclipsis.ai.routing"]
    assert len(events) == 1
    assert events[0]["query"] == query.strip()
    assert events[0]["engine"] == "alias"
    assert events[0]["outcome"] == "decided"
    assert events[0]["command"] == "/exposure"


@pytest.mark.parametrize("text,command", ALIASES)
def test_aliases_route_to_read_only_handlers_without_mutation_or_llm(monkeypatch, text, command):
    assert _read_only_alias(text) == command
    backend, telegram, confirmations = ReportBackend(), FakeTelegram(), Confirmations()

    def forbidden(*args, **kwargs):
        pytest.fail("Read-only alias must not enter mutation parsing, search, or LLM")

    monkeypatch.setattr("telegram_bot._propose_natural_action", forbidden)
    monkeypatch.setattr("telegram_bot._ask_question", forbidden)
    monkeypatch.setattr("telegram_bot.llm_factory", forbidden)
    monkeypatch.setattr("telegram_bot.web_search_factory", forbidden)
    monkeypatch.setattr("telegram_bot.GeminiIntentLLM", forbidden)

    def daily(send, *, selection):
        backend.calls.append(f"/daily {selection}" if selection else "/daily")
        send("Briefing")

    def quota(reader):
        backend.calls.append("/quota")
        return "Quota"

    monkeypatch.setattr("telegram_bot._run_daily_briefing", daily)
    monkeypatch.setattr("telegram_bot._quota_status", quota)
    handle_message(
        telegram_message(text), 42, backend, telegram, confirmations,
        intent_parser=object(), llm=object(), web_search=object(), quota_reader=object(),
    )
    if command == "/fx":
        expected = ["refresh_now", "fx"]
    elif command == "/exposure":
        expected = ["exposure"]
    elif command == "/results":
        expected = ["results"]
    elif command == "/results-ledger":
        expected = ["ledger-results"]
    elif command in {"/results-365", "/results-yearly"}:
        expected = ["performance"]
    else:
        expected = [command]
    if command.startswith("/daily"):
        expected.append("/quota")
    assert backend.calls == expected
    assert telegram.messages
    assert all(markup is None for markup in telegram.markups)
    assert confirmations.pending is None


@pytest.mark.parametrize("text", [
    "dodaj PKO do watchlisty",
    "usuń PKO z watchlisty",
    "dodaj 5 akcji PKO po 51 PLN do portfela",
    "usuń PKO z portfela",
    "nie pokaz limity",
    "nie podaj mi daily",
    "pokaz raport portfela i dodaj PKO",
    "pokaz pozycje i usun PKO",
    "dodaj walut do watchlisty",
    "jaki wpływ kursu ma na PKO?",
    "podaj daily token=private-value",
    "portfolio", "health", "",
])
def test_non_aliases_preserve_existing_intent_path(monkeypatch, text):
    assert _read_only_alias(text) is None
    calls = []
    monkeypatch.setattr(
        "telegram_bot._propose_natural_action",
        lambda source, *args: calls.append(source),
    )
    handle_message(telegram_message(text), 42, ReportBackend(), FakeTelegram())
    assert calls == ([text] if text else [])


@pytest.mark.parametrize("text", [
    "/fx", "/exposure@eclipsis", "/quota", "/daily watchlist", "/results-ledger",
    "/fx pokaz limity", "/ask pokaz limity", "/unknown podaj mi daily",
])
def test_slash_commands_bypass_alias_resolution(monkeypatch, text):
    assert _read_only_alias(text) is None

    def forbidden(*args, **kwargs):
        pytest.fail("Slash commands must bypass NL aliases and mutation parsing")

    monkeypatch.setattr("telegram_bot._read_only_alias", forbidden)
    monkeypatch.setattr("telegram_bot._propose_natural_action", forbidden)
    monkeypatch.setattr("telegram_bot._run_daily_briefing", lambda send, **kwargs: None)
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: "Quota")
    questions = []
    monkeypatch.setattr(
        "telegram_bot._ask_question",
        lambda question, *args, **kwargs: questions.append(question) or "Answer",
    )
    backend, telegram = ReportBackend(), FakeTelegram()
    handle_message(telegram_message(text), 42, backend, telegram, quota_reader=object())
    assert telegram.messages
    assert questions == (["pokaz limity"] if text.startswith("/ask") else [])
    if text == "/fx":
        assert backend.calls == ["refresh_now", "fx"]
    elif text == "/exposure@eclipsis":
        assert backend.calls == ["exposure"]
    elif text == "/results-ledger":
        assert backend.calls == ["ledger-results"]
    else:
        assert backend.calls == []
    if text == "/fx pokaz limity":
        assert "Użycie: /fx" in telegram.messages[0][1]


@pytest.mark.parametrize("text,command", ALIASES)
@pytest.mark.parametrize("user_id,chat_type", [(7, "private"), (42, "group")])
def test_aliases_require_authorized_private_chat(monkeypatch, text, command, user_id, chat_type):
    def forbidden(*args, **kwargs):
        pytest.fail("Unauthorized messages must not resolve or execute aliases")

    monkeypatch.setattr("telegram_bot._read_only_alias", forbidden)
    backend, telegram = ReportBackend(), FakeTelegram()
    handle_message(telegram_message(text, user_id, chat_type), 42, backend, telegram)
    assert backend.calls == []
    assert len(telegram.messages) == 1


def test_alias_resolution_logs_only_matched_phrase_and_command(caplog, monkeypatch):
    monkeypatch.setattr("telegram_bot._quota_status", lambda reader: "Quota")
    monkeypatch.setattr("telegram_bot._propose_natural_action", lambda *args: None)
    with caplog.at_level(logging.INFO, logger="eclipsis.ai.bot"):
        for text in ("  POKAŻ  UŻYCIE! ", "/quota", "pokaz uzycie token=private-value"):
            handle_message(telegram_message(text), 42, ReportBackend(), FakeTelegram())
    events = [record for record in caplog.records if getattr(record, "action", None) == "nl_alias"]
    assert len(events) == 1
    assert events[0].context == {"source_text": "pokaz uzycie", "command": "/quota"}
    assert "private-value" not in str(events[0].__dict__)


def test_alias_suggestions_require_independent_agreement_and_never_activate():
    from scripts.suggest_aliases import suggest_aliases

    def event(identifier, query="sprawdz stan limitow", method="quota.get", **changes):
        return {"request_id": identifier, "query": query, "engine": "gemini",
                "outcome": "decided", "confidence": 1.0, "method": method, **changes}

    assert suggest_aliases([event("one"), event("one")]) == {}
    assert suggest_aliases([event("one"), event("two")]) == {"sprawdz stan limitow": "/quota"}
    assert _read_only_alias("sprawdz stan limitow") is None
    assert suggest_aliases([event("one"), event("two", method="fx.impact")]) == {}
    assert suggest_aliases([event("one"), event("two", method="portfolio.remove")]) == {}
    for changes in ({"confidence": 0.8}, {"query_truncated": True}, {"engine": "alias"},
                    {"query": "nie pokaz limitow"}, {"query": "limity token=private-value"}):
        assert suggest_aliases([event("one", **changes), event("two", **changes)]) == {}


def test_local_read_classifier_builds_valid_decision_and_declines_writes():
    from services.telegram_actions import IntentParser, LOCAL_READ_PROMPT
    from services.llm.base import ServiceError

    class Local:
        read_only_classifier = True

        def format_response(self, text, prompt):
            assert prompt == LOCAL_READ_PROMPT
            return '{"method":"portfolio.results"}'

    parser = IntentParser(Local())
    decision = parser.parse("jaki jest wynik portfela w tym tygodniu")
    assert decision.method == "portfolio.results"
    assert not decision.requires_confirmation
    decision.check_ready()
    with pytest.raises(ServiceError, match="does not handle"):
        parser._model_plan(Local(), "usun wszystkie pozycje z portfela")


@pytest.mark.parametrize("method", ["unknown", "portfolio.remove", "ask.query", None, []])
def test_local_read_classifier_rejects_unsupported_decisions(method):
    from services.telegram_actions import IntentParser
    from services.llm.base import ServiceError

    class Local:
        read_only_classifier = True

        def format_response(self, text, prompt):
            return json.dumps({"method": method})

    with pytest.raises(ServiceError):
        IntentParser(Local()).parse("dowolna nieznana fraza")


def test_local_read_classifier_decline_uses_validated_fallback():
    from services.telegram_actions import IntentParser, PROMPT

    class Local:
        read_only_classifier = True

        def format_response(self, text, prompt):
            return '{"method":"unknown"}'

    class Fallback:
        def format_response(self, text, prompt):
            assert prompt == PROMPT
            return json.dumps({"intent": "read", "method": "quota.get", "args": {},
                               "confidence": 1.0, "requires_confirmation": False,
                               "missing_fields": []})

    assert IntentParser(Local(), fallback=Fallback()).parse("sprawdz stan limitow").method == "quota.get"


def test_alias_library_rejects_write_commands(tmp_path, monkeypatch):
    import telegram_bot

    library = tmp_path / "aliases.toml"
    library.write_text('[aliases]\n"example" = "/watch PKO"\n', encoding="utf-8")
    monkeypatch.setattr(telegram_bot, "ALIAS_LIBRARY_PATH", library)
    telegram_bot._alias_library.cache_clear()
    try:
        with pytest.raises(ValueError, match="Invalid read-only"):
            telegram_bot._alias_library()
    finally:
        telegram_bot._alias_library.cache_clear()
