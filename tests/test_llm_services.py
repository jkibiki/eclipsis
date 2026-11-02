import json
import logging
import sys
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from selenium.common.exceptions import (
    StaleElementReferenceException, TimeoutException, WebDriverException,
)

from services.llm import (
    GeminiAPIWebSearchEngine, GeminiWebSearchEngine, LMStudioLLMService, LocalLLMService,
    OllamaLLMService, RateLimitExceededError, WebSearchEngine, llm_factory,
    web_search_factory,
)
from services.llm.base import (
    AuthenticationError, ServiceConnectionError, ServiceError, ServiceTimeoutError,
)
from services.error_handling import classify
from services.llm.usage_limit import DailyLimitExceededError, DailyUsageLimiter
from sqlalchemy.exc import OperationalError
from services.llm.factory import GeminiIntentLLM, LOCAL_LLM_ENGINES, WEB_SEARCH_ENGINES
from services.llm.gemini_service import CopilotWebSearchEngine
from services.logging_config import ComponentFormatter, get_logger, request_id, setup_logging


def test_contracts_are_abstract():
    for contract in (LocalLLMService, WebSearchEngine):
        with pytest.raises(TypeError):
            contract()


@pytest.mark.parametrize("service,body,path", [
    (OllamaLLMService, {"response": "  Summary  "}, "/api/generate"),
    (LMStudioLLMService, {"choices": [{"message": {"content": "Summary"}}]},
     "/v1/chat/completions"),
])
def test_local_adapters_send_model_instructions_and_source(service, body, path, caplog):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=body)

    with caplog.at_level(logging.INFO), httpx.Client(
        transport=httpx.MockTransport(respond)
    ) as client:
        result = service(host="http://localhost:9000", model="mistral", client=client
                         ).format_response("Source", "Instructions")
    assert result == "Summary"
    # A cheap reachability preflight runs before every generation request.
    assert [call.method for call in calls] == ["GET", "POST"]
    assert calls[1].url.path == path
    payload = json.loads(calls[1].content)
    assert payload["model"] == "mistral"
    assert payload["stream"] is False
    assert "Instructions" in calls[1].content.decode()
    assert "Source" in calls[1].content.decode()
    records = [r for r in caplog.records if r.name.endswith(".llm")]
    assert [r.action for r in records] == ["request", "response"]
    assert records[-1].context["model"] == "mistral"
    assert records[-1].latency_ms >= 0


@pytest.mark.parametrize("json_output", [False, True])
def test_ollama_json_output_is_opt_in_through_factory(monkeypatch, json_output):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"response": "{}"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        service = OllamaLLMService(model="qwen2.5:1.5b", client=client)
        monkeypatch.setitem(LOCAL_LLM_ENGINES, "ollama", lambda: service)
        assert llm_factory("ollama", json_output=json_output).format_response("Source", "Instructions") == "{}"
    payload = json.loads(calls[-1].content)
    assert payload.get("format") == ("json" if json_output else None)
    assert payload.get("keep_alive") == ("30m" if json_output else None)
    assert payload.get("options") == (
        {"num_ctx": 2048, "num_predict": 48, "temperature": 0} if json_output else None
    )


def test_gemini_intent_fallback_disables_search_and_records_usage(monkeypatch, session_factory):
    from models import GeminiUsageEvent
    from sqlalchemy import select

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"confidence":1}' }]}}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 7},
        })

    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "true")
    original = GeminiAPIWebSearchEngine
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("services.llm.factory.GeminiAPIWebSearchEngine", lambda **options: original(
            api_key="fixture", client=client, **options,
        ))
        assert GeminiIntentLLM().format_response("usun BSP", "Return JSON only") == '{"confidence":1}'
    assert len(requests) == 1
    assert "tools" not in json.loads(requests[0].content)
    assert "gemini-3.1-flash-lite" in requests[0].url.path
    with session_factory() as session:
        event = session.scalar(select(GeminiUsageEvent))
        assert event.purpose == "intent_parse"
        assert event.http_sent is True
        assert event.search_enabled is False
        assert event.search_units == 0
        assert (event.input_tokens, event.output_tokens) == (12, 7)


def test_intent_timeout_does_not_change_general_ollama_timeout(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"response": "{}"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setitem(LOCAL_LLM_ENGINES, "ollama", lambda: OllamaLLMService(timeout=120, client=client))
        llm_factory("ollama", timeout=15).format_response("source", "instructions")
        assert requests[-1].extensions["timeout"]["read"] == 15
        llm_factory("ollama").format_response("source", "instructions")
        assert requests[-1].extensions["timeout"]["read"] == 120


@pytest.mark.parametrize("response,kind", [
    (httpx.Response(401), "auth"),
    (httpx.Response(403), "auth"),
    (httpx.Response(500, text="model requires more system memory"), "oom"),
    (httpx.Response(503), "http"),
    (httpx.Response(200, text="not json"), "response"),
    (httpx.Response(200, json={"response": ""}), "response"),
    (httpx.Response(200, json=[]), "response"),
    (httpx.Response(200, json={"error": "failure"}), "response"),
    (httpx.Response(200, json={"error": "out of memory"}), "oom"),
])
def test_ollama_error_categories(response, kind, caplog):
    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
        with pytest.raises(ServiceError) as caught:
            OllamaLLMService(client=client).format_response("Source", "Instructions")
    assert caught.value.kind == kind
    assert caplog.records[-1].context["error_kind"] == kind


@pytest.mark.parametrize("error,kind", [
    (httpx.ConnectError("offline"), "connection"),
    (httpx.ReadTimeout("slow"), "timeout"),
])
def test_local_network_errors(error, kind):
    def fail(request):
        raise error

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(ServiceError) as caught:
            OllamaLLMService(client=client).format_response("Source", "Instructions")
    assert caught.value.kind == kind


def test_local_configuration_and_lm_studio_invalid_content(monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "mistral:7b")
    monkeypatch.setenv("OLLAMA_HOST", "http://localhost:11435")
    monkeypatch.setenv("OLLAMA_TIMEOUT", "120")
    service = OllamaLLMService()
    assert (service.model, service.host, service.timeout) == (
        "mistral:7b", "http://localhost:11435", 120
    )
    with pytest.raises(ValueError):
        OllamaLLMService(timeout=0)
    with pytest.raises(ValueError):
        OllamaLLMService(host="file:///tmp/model")
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": []})
    )) as client:
        with pytest.raises(ServiceError, match="invalid"):
            LMStudioLLMService(client=client).format_response("Source", "Instructions")


def test_gemini_defaults_to_one_model_without_automatic_backup(monkeypatch):
    monkeypatch.delenv("GEMINI_API_MODELS", raising=False)
    engine = GeminiAPIWebSearchEngine(api_key="test-api-key")
    assert engine.models == ["gemini-3.1-flash-lite"]


def test_gemini_api_sends_key_and_returns_generated_text(monkeypatch, caplog):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"candidates": [{"content": {
            "parts": [{"text": "  Gemini answer  "}, {"text": "\nwith details"}],
        }}]})

    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    monkeypatch.setenv("GEMINI_API_MODELS", "gemini-test")
    monkeypatch.setenv("GEMINI_API_TIMEOUT", "12")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        answer = GeminiAPIWebSearchEngine(client=client).ask("Question")
    assert answer == "Gemini answer\nwith details"
    assert requests[0].url.path.endswith("/models/gemini-test:generateContent")
    assert requests[0].headers["x-goog-api-key"] == "test-api-key"
    payload = json.loads(requests[0].content)
    prompt = payload["contents"][0]["parts"][0]["text"]
    assert prompt.endswith("\n\nQuestion")
    assert date.today().isoformat() in prompt
    assert "tools" not in payload
    assert "test-api-key" not in caplog.text
    assert GeminiAPIWebSearchEngine().timeout == 12
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        GeminiAPIWebSearchEngine(client=client).ask("Question")
    assert json.loads(requests[-1].content)["tools"] == [{"google_search": {}}]


def test_gemini_prompt_config_reloads_without_restart(monkeypatch, tmp_path):
    path = tmp_path / "prompts.toml"
    monkeypatch.setenv("ECLIPSIS_PROMPTS_FILE", str(path))
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Answer"}]}}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", models=["fixture"], client=client)
        for label in ("First", "Second"):
            path.write_text('[prompts]\ngemini_request = "' + label + ' $current_date $question"\n', encoding="utf-8")
            assert engine.ask("Question with $literal and {braces}") == "Answer"
    assert requests[0]["contents"][0]["parts"][0]["text"].startswith("First " + date.today().isoformat())
    assert requests[1]["contents"][0]["parts"][0]["text"].startswith("Second " + date.today().isoformat())
    assert requests[1]["contents"][0]["parts"][0]["text"].endswith("Question with $literal and {braces}")


@pytest.mark.parametrize("configuration", [
    None, "broken = [", "[prompts]\n", '[prompts]\ngemini_request = ""',
    '[prompts]\ngemini_request = "Missing question $current_date"',
    '[prompts]\ngemini_request = "$current_date $question $unknown"',
])
def test_invalid_prompt_configuration_never_sends_http(monkeypatch, tmp_path, configuration, session_factory):
    from services.llm.usage_ledger import GeminiUsageLedger

    path = tmp_path / "prompts.toml"
    if configuration is not None:
        path.write_text(configuration, encoding="utf-8")
    monkeypatch.setenv("ECLIPSIS_PROMPTS_FILE", str(path))
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    ledger = GeminiUsageLedger(session_factory=session_factory)
    requests = []
    with httpx.Client(transport=httpx.MockTransport(lambda request: requests.append(request))) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", models=["fixture"], client=client, usage_ledger=ledger)
        with pytest.raises(ServiceError) as error:
            engine.ask("Question")
    assert error.value.kind == "configuration"
    assert requests == []
    assert ledger.snapshot()["used"] == 0


def test_default_prompt_path_does_not_depend_on_working_directory(monkeypatch, tmp_path):
    from services.llm.prompts import render_prompt

    monkeypatch.delenv("ECLIPSIS_PROMPTS_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    result = render_prompt("gemini_request", current_date="2026-10-17", question="Question")
    assert "2026-10-17" in result
    assert result.endswith("\n\nQuestion")


def test_prompt_config_accepts_utf8_bom_and_literal_dollar(monkeypatch, tmp_path):
    from services.llm.prompts import render_prompt

    path = tmp_path / "prompts.toml"
    path.write_text('[prompts]\ngemini_request = "$$5 $current_date $question"', encoding="utf-8-sig")
    monkeypatch.setenv("ECLIPSIS_PROMPTS_FILE", str(path))
    assert render_prompt("gemini_request", current_date="today", question="Question") == "$5 today Question"


@pytest.mark.parametrize(("metadata", "expected_usage", "expected_grounding"), [
    ({}, {}, {}),
    ({"usageMetadata": None, "groundingMetadata": None}, {}, {}),
    ({
        "usageMetadata": {
            "promptTokenCount": 277, "candidatesTokenCount": 1851,
            "totalTokenCount": 4109, "thoughtsTokenCount": 1981,
            "cachedContentTokenCount": 0, "private": "not-logged",
        },
        "groundingMetadata": {
            "webSearchQueries": ["private query"],
            "groundingChunks": [{}, {}], "groundingSupports": [{}],
        },
    }, {"input": 277, "output": 1851, "total": 4109, "thinking": 1981, "cached": 0},
     {"queries": 1, "chunks": 2, "supports": 1}),
    ({
        "usageMetadata": {
            "promptTokenCount": True, "candidatesTokenCount": "12",
            "totalTokenCount": -1,
        },
        "groundingMetadata": {"webSearchQueries": "not a list"},
    }, {}, {}),
])
def test_gemini_logs_usage_and_grounding_without_sensitive_metadata(
    monkeypatch, caplog, metadata, expected_usage, expected_grounding,
):
    from services.logging_config import ComponentFormatter

    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    payload = {
        "candidates": [{
            "content": {"parts": [{"text": "Answer"}]},
            "groundingMetadata": metadata.get("groundingMetadata"),
        }],
        "usageMetadata": metadata.get("usageMetadata"),
    }
    with caplog.at_level(logging.INFO), httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    ) as client:
        assert GeminiAPIWebSearchEngine(
            api_key="test-api-key", models=["test-model"], client=client,
        ).ask("Question") == "Answer"
    record = next(record for record in caplog.records if record.msg == "Search response")
    context = json.loads(ComponentFormatter().format(record))["context"]
    assert context["http_status"] == 200
    assert context["google_search_enabled"] is True
    assert context["usage"] == expected_usage
    assert context["grounding"] == expected_grounding
    assert "private query" not in ComponentFormatter().format(record)
    assert "not-logged" not in ComponentFormatter().format(record)


@pytest.mark.parametrize(("response", "error_type", "kind"), [
    (httpx.Response(401, json={"error": {"message": "invalid key"}}),
     AuthenticationError, "auth"),
    (httpx.Response(403, json={"error": {"status": "RESOURCE_EXHAUSTED"}}),
     RateLimitExceededError, "quota"),
    (httpx.Response(429, json={"error": {"message": "Too many requests"}}),
     RateLimitExceededError, "quota"),
    (httpx.Response(503), ServiceError, "overloaded"),
    (httpx.Response(200, json={"candidates": []}), ServiceError, "response"),
])
def test_gemini_api_errors_are_categorized(monkeypatch, caplog, response, error_type, kind):
    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
        with pytest.raises(error_type) as caught:
            GeminiAPIWebSearchEngine(client=client).ask("Question")
    assert caught.value.kind == kind
    errors = [record for record in caplog.records if getattr(record, "action", "") == "error"]
    assert errors[-1].context["http_status"] == response.status_code
    if kind == "quota":
        assert caught.value.cause


def test_gemini_api_missing_key_and_timeout_are_controlled(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ServiceError, match="GEMINI_API_KEY"):
        GeminiAPIWebSearchEngine()
    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow"))
    )) as client:
        with pytest.raises(ServiceTimeoutError):
            GeminiAPIWebSearchEngine(client=client).ask("Question")


def test_gemini_api_iterates_models_until_one_answers(monkeypatch):
    models = []
    failures = [httpx.Response(503, json={"error": {"message": "high demand"}}),
                httpx.Response(404, json={"error": {"message": "no longer available"}}),
                httpx.Response(429, json={"error": {"message": "quota"}})]

    def respond(request):
        models.append(request.url.path.rsplit("/", 1)[-1].split(":")[0])
        if len(models) <= len(failures):
            return failures[len(models) - 1]
        return httpx.Response(200, json={"candidates": [{"content": {
            "parts": [{"text": "Fallback answer"}]}}]})

    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    monkeypatch.setenv("GEMINI_API_MODELS", " a, b ,a,c,d,")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        answer = GeminiAPIWebSearchEngine(client=client).ask("Question")
    assert answer == "Fallback answer"
    assert models == ["a", "b", "c", "d"]


def test_gemini_api_does_not_iterate_on_auth_error(monkeypatch):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    monkeypatch.setenv("GEMINI_API_MODELS", "a,b")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(AuthenticationError):
            GeminiAPIWebSearchEngine(client=client).ask("Question")
    assert len(calls) == 1


def _limiter(session_factory, limit, day="2026-10-13"):
    clock = lambda: datetime.fromisoformat(f"{day}T12:00:00").replace(  # noqa: E731
        tzinfo=ZoneInfo("America/Los_Angeles"))
    return DailyUsageLimiter("gemini", limit, session_factory=session_factory, clock=clock)


def test_daily_limiter_counts_per_day_and_rejects_over_limit(session_factory):
    limiter = _limiter(session_factory, 2)
    assert [limiter.reserve("X"), limiter.reserve("X")] == [1, 2]
    with pytest.raises(DailyLimitExceededError) as caught:
        limiter.reserve("X")
    assert caught.value.kind == "daily_limit" and "2" in caught.value.cause
    assert "o północy czasu pacyficznego (America/Los_Angeles)" in caught.value.cause
    assert classify(caught.value) == "daily_limit"
    assert _limiter(session_factory, 2, day="2026-10-14").reserve("X") == 1
    assert DailyUsageLimiter("other", 1, session_factory=session_factory).reserve("X") == 1
    assert _limiter(session_factory, 3).reserve("X") == 3


def test_daily_limiter_reports_current_pacific_day_count(session_factory):
    limiter = _limiter(session_factory, 3)
    assert limiter.current_count() == 0
    assert limiter.reserve("X") == 1
    assert limiter.reserve("X") == 2
    assert limiter.current_count() == 2
    assert _limiter(session_factory, 3, day="2026-10-14").current_count() == 0


@pytest.mark.parametrize("before,after,days", [
    ("2026-01-15T07:59:59+00:00", "2026-01-15T08:00:00+00:00",
     ("2026-01-14", "2026-01-15")),
    ("2026-07-15T06:59:59+00:00", "2026-07-15T07:00:00+00:00",
     ("2026-07-14", "2026-07-15")),
])
def test_daily_limiter_resets_at_pacific_midnight(session_factory, before, after, days):
    from models import ApiUsage

    now = datetime.fromisoformat(before)
    limiter = DailyUsageLimiter("gemini", 1, session_factory=session_factory, clock=lambda: now)
    assert limiter.reserve("X") == 1
    with pytest.raises(DailyLimitExceededError):
        limiter.reserve("X")
    now = datetime.fromisoformat(after)
    assert limiter.reserve("X") == 1
    with session_factory() as session:
        rows = session.query(ApiUsage).filter_by(service="gemini").order_by(ApiUsage.day).all()
        assert [(row.day.isoformat(), row.count) for row in rows] == [(day, 1) for day in days]


@pytest.mark.parametrize("start,within_day,next_day", [
    ("2026-03-08T08:00:00+00:00",
     ("2026-03-08T09:59:59+00:00", "2026-03-08T10:00:00+00:00",
      "2026-03-09T06:59:59+00:00"),
     "2026-03-09T07:00:00+00:00"),
    ("2026-11-01T07:00:00+00:00",
     ("2026-11-01T08:30:00+00:00", "2026-11-01T09:30:00+00:00",
      "2026-11-02T07:59:59+00:00"),
     "2026-11-02T08:00:00+00:00"),
])
def test_daily_limiter_keeps_same_bucket_across_dst(
    session_factory, start, within_day, next_day,
):
    now = datetime.fromisoformat(start)
    limiter = DailyUsageLimiter("gemini", 1, session_factory=session_factory, clock=lambda: now)
    assert limiter.reserve("X") == 1
    for instant in within_day:
        now = datetime.fromisoformat(instant)
        with pytest.raises(DailyLimitExceededError):
            limiter.reserve("X")
    now = datetime.fromisoformat(next_day)
    assert limiter.reserve("X") == 1


def test_daily_limiter_default_clock_uses_pacific_time():
    assert DailyUsageLimiter("gemini", 1).clock().tzinfo == ZoneInfo("America/Los_Angeles")


def test_daily_limiter_zero_disables_and_env_is_validated(monkeypatch):
    assert DailyUsageLimiter("gemini", 0, session_factory=lambda: 1 / 0).reserve("X") is None
    monkeypatch.setenv("GEMINI_API_DAILY_LIMIT", "")
    assert DailyUsageLimiter.from_env("gemini", "GEMINI_API_DAILY_LIMIT").limit == 100
    for bad in ("-1", "ten"):
        monkeypatch.setenv("GEMINI_API_DAILY_LIMIT", bad)
        with pytest.raises(ValueError, match="GEMINI_API_DAILY_LIMIT"):
            DailyUsageLimiter.from_env("gemini", "GEMINI_API_DAILY_LIMIT")


def test_daily_limiter_fails_closed_when_database_is_unavailable():
    def broken():
        raise OperationalError("select", {}, Exception("db down"))

    with pytest.raises(ServiceConnectionError, match="counter unavailable"):
        DailyUsageLimiter("gemini", 5, session_factory=broken).reserve("X")


def test_gemini_api_does_not_call_google_after_daily_limit(monkeypatch, session_factory):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"candidates": [{"content": {
            "parts": [{"text": "Answer"}]}}]})

    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    monkeypatch.setenv("GEMINI_API_MODELS", "a,b")
    limiter = _limiter(session_factory, 1)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        engine = GeminiAPIWebSearchEngine(client=client, limiter=limiter)
        assert engine.ask("Question") == "Answer"
        with pytest.raises(DailyLimitExceededError):
            engine.ask("Question")
    assert len(calls) == 1


def test_gemini_api_counts_each_model_attempt(monkeypatch, session_factory):
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"candidates": [{"content": {
            "parts": [{"text": "Answer"}]}}]})

    monkeypatch.setenv("GEMINI_API_KEY", "test-api-key")
    monkeypatch.setenv("GEMINI_API_MODELS", "a,b")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        engine = GeminiAPIWebSearchEngine(client=client, limiter=_limiter(session_factory, 2))
        assert engine.ask("Question") == "Answer"
        with pytest.raises(DailyLimitExceededError):
            engine.ask("Question")
    assert len(calls) == 2


def test_gemini_default_uses_api_and_never_falls_back_to_browser(monkeypatch):
    calls = []

    class FailingAPI(WebSearchEngine):
        def ask(self, question):
            raise ServiceError("API unavailable", "connection")

    class BrowserFallback(WebSearchEngine):
        browser_based = True

        def ask(self, question):
            calls.append(question)
            return "browser answer"

    assert WEB_SEARCH_ENGINES["gemini"] is GeminiAPIWebSearchEngine
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "gemini", FailingAPI)
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "copilot", BrowserFallback)
    monkeypatch.setenv("WEB_SEARCH_ENGINE", "gemini")
    monkeypatch.setenv("WEB_SEARCH_FALLBACK", "copilot")
    with pytest.raises(ServiceError, match="API unavailable"):
        web_search_factory().ask("Question")
    assert calls == []


def test_factories_are_configurable_and_fallback_is_explicit(monkeypatch, caplog):
    calls = []

    class Search(WebSearchEngine):
        def ask(self, question):
            calls.append(question)
            return "Raw answer"

    class Formatter(LocalLLMService):
        def format_response(self, text, prompt):
            return f"{prompt}: {text}"

    monkeypatch.setitem(WEB_SEARCH_ENGINES, "test", Search)
    monkeypatch.setitem(LOCAL_LLM_ENGINES, "test", Formatter)
    monkeypatch.setenv("WEB_SEARCH_ENGINE", "missing")
    monkeypatch.delenv("WEB_SEARCH_FALLBACK", raising=False)
    with pytest.raises(ServiceError):
        web_search_factory().ask("Question")
    assert calls == []
    monkeypatch.setenv("WEB_SEARCH_FALLBACK", "test")
    assert web_search_factory().ask("Question") == "Raw answer"
    monkeypatch.setenv("LOCAL_LLM_ENGINE", "test")
    assert llm_factory().format_response("Raw", "Short") == "Short: Raw"
    monkeypatch.setenv("LOCAL_LLM_ENGINE", "missing")
    monkeypatch.setenv("LOCAL_LLM_FALLBACK", "test")
    assert llm_factory().format_response("Raw", "Short") == "Short: Raw"
    monkeypatch.delenv("LOCAL_LLM_FALLBACK")
    assert llm_factory().format_response("Raw", "Short") == "Raw"
    assert "Returning original web answer" in caplog.text


@pytest.mark.parametrize("engine,prefix", [("ollama", "OLLAMA"), ("lm_studio", "LM_STUDIO")])
def test_invalid_local_model_url_returns_original_answer(monkeypatch, engine, prefix):
    monkeypatch.setenv(f"{prefix}_HOST", "http://localhost:bad-port")
    monkeypatch.delenv("LOCAL_LLM_FALLBACK", raising=False)
    assert llm_factory(engine).format_response("Raw web answer", "Short") == "Raw web answer"


class Element:
    def __init__(self, text=""):
        self.text = text
        self.keys = []

    def is_displayed(self):
        return True

    def is_enabled(self):
        return True

    def click(self):
        raise WebDriverException("click intercepted by Gemini's floating label")

    def send_keys(self, keys):
        self.keys.append(keys)

    def find_elements(self, by, selector):
        return []

    def get_attribute(self, name):
        return None


class Browser:
    current_url = "https://gemini.google.com/app"

    def __init__(self, mode="ok"):
        self.mode = mode
        self.editor = Element()
        self.polls = 0
        self.closed = False
        self.stale_raised = False

    def set_page_load_timeout(self, timeout):
        self.timeout = timeout

    def get(self, url):
        self.url = url
        if self.mode == "network":
            raise WebDriverException("offline")

    def find_elements(self, by, selector):
        if selector == GeminiWebSearchEngine.auth_selector:
            return [Element("Sign in")] if self.mode == "auth" or (
                self.mode == "auth_after_send" and self.editor.keys
            ) else []
        if selector == GeminiWebSearchEngine.input_selector:
            return [self.editor]
        if selector == GeminiWebSearchEngine.busy_selector:
            return [Element()] if self.polls == 2 else []
        if selector == GeminiWebSearchEngine.response_selector:
            if not self.editor.keys or self.mode == "timeout":
                return [Element("Stale answer")]
            if self.mode == "stale" and not self.stale_raised:
                self.stale_raised = True
                raise StaleElementReferenceException("response node was rerendered")
            self.polls += 1
            return [Element("Stale answer"), Element("Partial" if self.polls < 3 else "Final answer")]
        return []

    def quit(self):
        self.closed = True


@pytest.fixture
def browser_clock(monkeypatch):
    clock = [0]

    def tick():
        clock[0] += .5
        return clock[0]

    class Wait:
        def __init__(self, driver, timeout):
            self.driver = driver

        def until(self, condition):
            for _ in range(20):
                value = condition(self.driver)
                if value:
                    return value
            raise TimeoutException()

    monkeypatch.setattr("services.llm.gemini_service.time", SimpleNamespace(monotonic=tick))
    monkeypatch.setattr("services.llm.gemini_service.WebDriverWait", Wait)


def test_gemini_waits_for_new_complete_response_and_closes_browser(
    browser_clock, caplog, monkeypatch,
):
    monkeypatch.delenv("GEMINI_TIMEOUT", raising=False)
    browser = Browser()
    with caplog.at_level(logging.INFO):
        answer = GeminiWebSearchEngine(driver_factory=lambda: browser).ask("Question")
    assert answer == "Final answer"
    assert browser.closed
    assert browser.timeout == 90
    assert browser.editor.keys[0] == "Question"
    assert browser.polls >= 5
    assert caplog.records[-1].context["response"] == "Final answer"


def test_gemini_retries_after_response_node_is_rerendered(browser_clock):
    browser = Browser(mode="stale")
    answer = GeminiWebSearchEngine(driver_factory=lambda: browser).ask("Question")
    assert answer == "Final answer"
    assert browser.stale_raised
    assert browser.closed


def test_gemini_detects_visible_sign_in_button_when_service_login_link_is_hidden():
    class SignInControl(Element):
        def __init__(self, text, visible):
            super().__init__(text)
            self.visible = visible

        def is_displayed(self):
            return self.visible

    class Page:
        current_url = "https://gemini.google.com/app"

        def find_elements(self, by, selector):
            return [
                SignInControl("Sign in", visible=False),
                SignInControl("Sign in", visible=True),
            ]

    assert GeminiWebSearchEngine(headless=True)._login_required(Page())


def test_copilot_keeps_30_second_default(monkeypatch):
    monkeypatch.delenv("COPILOT_TIMEOUT", raising=False)
    assert CopilotWebSearchEngine().timeout == 30


@pytest.mark.parametrize("mode,kind", [
    ("auth", "auth"), ("auth_after_send", "auth"),
    ("timeout", "timeout"), ("network", "connection"),
])
def test_browser_failures_close_driver(browser_clock, mode, kind):
    browser = Browser(mode)
    with pytest.raises(ServiceError) as caught:
        GeminiWebSearchEngine(driver_factory=lambda: browser).ask("Question")
    assert caught.value.kind == kind
    assert browser.closed


@pytest.mark.parametrize("url,requires_login", [
    ("https://accounts.google.com/login", True),
    ("https://gemini.google.com/app?return=accounts.google.com", False),
    ("https://accounts.google.com.example.org/", False),
])
def test_browser_login_detection_checks_exact_hostname(browser_clock, url, requires_login):
    browser = Browser()
    browser.current_url = url
    engine = GeminiWebSearchEngine(driver_factory=lambda: browser)
    if requires_login:
        with pytest.raises(ServiceError) as caught:
            engine.ask("Question")
        assert caught.value.kind == "auth"
    else:
        assert engine.ask("Question") == "Final answer"
    assert browser.closed


def test_missing_chromium_is_a_service_error():
    def unavailable():
        raise WebDriverException("missing")

    with pytest.raises(ServiceError) as caught:
        GeminiWebSearchEngine(driver_factory=unavailable).ask("Question")
    assert caught.value.kind == "connection"


def test_browser_preserves_source_urls(browser_clock):
    class Source(Element):
        def get_attribute(self, name):
            return "https://example.org/market"

    class Response(Element):
        def find_elements(self, by, selector):
            return [Source(), Source()]

    class SourceBrowser(Browser):
        def find_elements(self, by, selector):
            elements = super().find_elements(by, selector)
            if selector == GeminiWebSearchEngine.response_selector and self.editor.keys:
                elements[-1] = Response(elements[-1].text)
            return elements

    browser = SourceBrowser()
    answer = GeminiWebSearchEngine(driver_factory=lambda: browser).ask("Question")
    assert answer == "Final answer\n\nŹródła/linki:\nhttps://example.org/market"


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_timeout_configuration_must_be_finite_and_positive(timeout):
    for service in (OllamaLLMService, GeminiWebSearchEngine):
        with pytest.raises(ValueError):
            service(timeout=timeout)


@pytest.mark.parametrize("json_format", [True, False])
def test_structured_logging_redacts_context_messages_and_tracebacks(monkeypatch, json_format):
    monkeypatch.setenv("EXAMPLE_API_KEY", "private-example-value")
    record = logging.LogRecord("eclipsis.ai.llm", logging.ERROR, "", 1,
                               "api_key=private-example-value", (), None)
    record.context = {
        "token": "private-example-value",
        "nested": [{"response": "Bearer " + "example-bearer-value" +
                    " https://api.telegram.org/bot123:abc/sendMessage"}],
    }
    record.action = "error"
    record.latency_ms = 123
    error_message = "Bearer " + "traceback-example-value"
    try:
        raise RuntimeError(error_message)
    except RuntimeError:
        record.exc_info = sys.exc_info()
    token = request_id.set("request-123")
    try:
        output = ComponentFormatter(json_format).format(record)
    finally:
        request_id.reset(token)
    assert "private-example-value" not in output
    assert "123:abc" not in output
    assert "example-bearer-value" not in output
    assert "traceback-example-value" not in output
    if json_format:
        data = json.loads(output)
        assert data["component"] == "llm"
        assert data["request_id"] == "request-123"
        assert data["action"] == "error"
        assert data["latency_ms"] == 123
        assert "Traceback" in data["error"]


def test_structured_and_environment_redaction_cover_password_and_access_key_aliases(monkeypatch):
    password = "example-password-alias-value"
    access_key = "example-access-alias-value"
    monkeypatch.setenv("DB_PWD", password)
    monkeypatch.setenv("SERVICE_ACCESS_KEY", access_key)
    record = logging.LogRecord("eclipsis.ai.llm", logging.INFO, "", 1,
                               f"question: {password} {access_key}", (), None)
    record.context = {"pwd": password, "access_key": access_key, "access-key": access_key}
    output = ComponentFormatter().format(record)
    assert password not in output
    assert access_key not in output
    assert all(value == "***" for value in json.loads(output)["context"].values())


@pytest.mark.parametrize("database_enabled", [False, True])
def test_rotating_component_logs_are_separate_and_setup_is_idempotent(
    tmp_path, monkeypatch, database_enabled, db, session_factory,
):
    from sqlalchemy import select
    from logging_config import DatabaseLogHandler
    from models import Log

    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("LOG_TO_DB", str(database_enabled).lower())
    monkeypatch.setattr(
        "services.logging_config.DatabaseLogHandler",
        lambda: DatabaseLogHandler(session_factory=session_factory),
    )
    names = ["eclipsis.ai", "eclipsis.ai.llm", "eclipsis.ai.web_search", "eclipsis.ai.bot",
             "eclipsis.ai.routing"]
    previous = [(logging.getLogger(name), logging.getLogger(name).handlers[:],
                 logging.getLogger(name).level, logging.getLogger(name).propagate) for name in names]
    try:
        setup_logging()
        setup_logging()
        for component in ("llm", "web_search", "bot", "routing"):
            get_logger(component).info(component, extra={"action": "test"})
        for component in ("llm", "web_search", "bot", "routing"):
            lines = (tmp_path / f"{component}.log").read_text().splitlines()
            assert len(lines) == 1
            assert json.loads(lines[0])["component"] == component
            handler = get_logger(component).handlers[0]
            assert handler.maxBytes > 0 and handler.backupCount == 3
        for handler in get_logger("routing").handlers:
            handler.flush()
        stored = list(db.scalars(select(Log).where(Log.logger_name == "eclipsis.ai.routing")))
        assert len(stored) == int(database_enabled)
    finally:
        for logger, handlers, level, propagate in previous:
            for handler in logger.handlers:
                if handler not in handlers:
                    handler.close()
            logger.handlers = handlers
            logger.setLevel(level)
            logger.propagate = propagate
