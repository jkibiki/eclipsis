import json
import logging

import pytest

from telegram_bot import Confirmations, _read_only_alias, handle_message
from test_telegram_bot import FakeTelegram, telegram_message
from test_telegram_fx import ReportBackend


ALIASES = [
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
    "portfolio", "health", "quota", "",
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
    "/fx", "/exposure@eclipsis", "/quota", "/daily watchlist",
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
