import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from services.llm.cloud_monitoring import (
    CloudMonitoringReader, MonitoringReaderError, _aggregate, monitoring_windows,
)
from services.llm.base import ServiceError, ServiceTimeoutError
from services.llm.factory import WEB_SEARCH_ENGINES
from services.llm.gemini_api_service import GeminiAPIWebSearchEngine, RateLimitExceededError
from services.llm.search_allowance import (
    SearchAllowanceUnavailable, select_search_tier,
)
from services.llm.usage_limit import DailyUsageLimiter


FIXTURES = Path(__file__).parent / "fixtures" / "cloud_monitoring"
NOW = datetime(2026, 10, 15, 19, 2, tzinfo=timezone.utc)
METRIC = (
    "generativelanguage.googleapis.com/quota/"
    "generate_content_search_request_usage/usage"
)


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


def test_monitoring_reader_paginates_and_preserves_dimensions_and_metric_kind():
    calls = []

    def respond(request):
        calls.append(request)
        assert request.headers["Authorization"] == " ".join(("Bearer", "fixture-token"))
        if request.url.path.endswith("/metricDescriptors"):
            if request.url.params.get("pageToken"):
                return httpx.Response(200, json={"metricDescriptors": [{
                    "type": "generativelanguage.googleapis.com/quota/"
                    "generate_content_search_request_usage/limit",
                    "metricKind": "GAUGE", "valueType": "INT64", "unit": "1",
                    "labels": [{"key": "another_dimension"}],
                }]})
            first = _fixture("metric_descriptors.json")["metricDescriptors"][0]
            return httpx.Response(200, json={
                "metricDescriptors": [first], "nextPageToken": "descriptor-page-2",
            })
        metric_filter = request.url.params["filter"]
        if request.url.params.get("pageToken") == "series-page-2":
            series = _fixture("time_series.json")["timeSeries"][0]
            series["metric"]["labels"] = {"fixture_dimension": "SECOND_REDACTED"}
            return httpx.Response(200, json={"timeSeries": [series]})
        if metric_filter.endswith("/usage\"") and "interval.startTime" in request.url.params:
            return httpx.Response(200, json={
                "timeSeries": _fixture("time_series.json")["timeSeries"],
                "nextPageToken": "series-page-2",
            })
        point = {
            "interval": {"startTime": "2026-10-15T19:00:00Z",
                         "endTime": "2026-10-15T19:01:00Z"},
            "value": {"int64Value": "9"},
        }
        return httpx.Response(200, json={"timeSeries": [{
            "metric": {"labels": {"another_dimension": "REDACTED"}},
            "resource": {"type": "global", "labels": {"project_id": "REDACTED"}},
            "points": [point],
        }]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        report = CloudMonitoringReader(
            "project-fixture", lambda: "fixture-token", client=client,
            clock=lambda: NOW,
        ).read()

    assert report.status == "ok"
    assert len([call for call in calls if call.url.path.endswith("/metricDescriptors")]) == 2
    usage = [item for item in report.observations if item.metric_type.endswith("/usage")]
    limit = [item for item in report.observations if item.metric_type.endswith("/limit")]
    assert len(usage) == 4
    assert all(item.metric_kind == "DELTA" and item.value == 5 for item in usage)
    assert usage[0].dimensions["metric_labels"] == {"fixture_dimension": "REDACTED"}
    assert usage[0].descriptor_labels == ("fixture_dimension",)
    assert len(limit) == 2 and all(item.metric_kind == "GAUGE" and item.value == 9 for item in limit)
    assert all(item.aggregation in {"delta", "gauge"} for item in report.observations)
    # Raw quota limits are not interpreted as free Search allowance.
    assert all(value["verified"] is False and value["remaining"] is None
               for value in CloudMonitoringReader(
                   "project-fixture", lambda: "x", client=httpx.Client(
                       transport=httpx.MockTransport(lambda request: httpx.Response(
                           200, json={"metricDescriptors": []},
                       ))
                   ), clock=lambda: NOW,
               ).search_allowances().values())


def test_missing_or_ambiguous_metric_labels_never_become_allowance():
    def respond(request):
        if request.url.path.endswith("/metricDescriptors"):
            descriptor = _fixture("metric_descriptors.json")["metricDescriptors"][0]
            descriptor["labels"] = [{"key": "model"}, {"key": "limit_name"}]
            return httpx.Response(200, json={"metricDescriptors": [descriptor]})
        series = _fixture("time_series.json")["timeSeries"][0]
        series["metric"]["labels"] = {}
        return httpx.Response(200, json={"timeSeries": [series, series]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        reader = CloudMonitoringReader(
            "project-fixture", lambda: "token", client=client, clock=lambda: NOW,
        )
        report = reader.read()
        allowances = reader.search_allowances()
    assert report.observations
    assert all(item.dimensions["metric_labels"] == {} for item in report.observations)
    assert all(item.descriptor_labels == ("model", "limit_name")
               for item in report.observations)
    assert all(not value["verified"] and value["remaining"] is None
               for value in allowances.values())


@pytest.mark.parametrize(("kind", "values", "expected"), [
    ("GAUGE", [2, 8], 8),
    ("DELTA", [2, 3], 5),
])
def test_monitoring_aggregation_respects_metric_kind(kind, values, expected):
    points = []
    for minute, value in enumerate(values, 1):
        points.append({
            "interval": {
                "startTime": f"2026-10-15T19:0{minute - 1}:00Z",
                "endTime": f"2026-10-15T19:0{minute}:00Z",
            },
            "value": {"int64Value": str(value)},
        })
    window = (
        datetime(2026, 10, 15, 19, 0, tzinfo=timezone.utc),
        NOW,
    )
    value, observed_at, reason = _aggregate(
        kind, points, window,
    )
    assert (value, observed_at, reason) == (expected, NOW, None)


def test_cumulative_metric_requires_a_window_baseline():
    start = NOW - timedelta(minutes=1)
    points = [
        {"interval": {"endTime": start.isoformat()},
         "value": {"int64Value": "5"}},
        {"interval": {"endTime": NOW.isoformat()},
         "value": {"int64Value": "8"}},
    ]
    assert _aggregate("CUMULATIVE", points, (start, NOW))[0] == 3
    assert _aggregate("CUMULATIVE", points[1:], (start, NOW))[0] is None


def test_monitoring_does_not_sum_gauges_or_accept_overlapping_delta():
    gauge = [{
        "interval": {"endTime": "2026-10-15T19:01:00Z"},
        "value": {"int64Value": "100"},
    }, {
        "interval": {"endTime": "2026-10-15T19:02:00Z"},
        "value": {"int64Value": "120"},
    }]
    assert _aggregate("GAUGE", gauge, (NOW - timedelta(hours=1), NOW))[0] == 120
    overlap = [{
        "interval": {
            "startTime": "2026-10-15T18:00:00Z",
            "endTime": "2026-10-15T19:01:00Z",
        },
        "value": {"int64Value": "4"},
    }]
    assert _aggregate("DELTA", overlap, (NOW - timedelta(minutes=1), NOW))[0] is None
    duplicate_intervals = [
        {"interval": {
            "startTime": "2026-10-15T19:00:00Z",
            "endTime": "2026-10-15T19:02:00Z",
        }, "value": {"int64Value": "4"}},
        {"interval": {
            "startTime": "2026-10-15T19:01:00Z",
            "endTime": "2026-10-15T19:03:00Z",
        }, "value": {"int64Value": "5"}},
    ]
    assert _aggregate(
        "DELTA", duplicate_intervals,
        (datetime(2026, 10, 15, 19, 0, tzinfo=timezone.utc),
         datetime(2026, 10, 15, 19, 3, tzinfo=timezone.utc)),
    )[0] is None
    cumulative = [
        {"interval": {"endTime": "2026-10-15T19:01:00Z"}, "value": {"int64Value": "9"}},
        {"interval": {"endTime": "2026-10-15T19:02:00Z"}, "value": {"int64Value": "2"}},
    ]
    assert _aggregate("CUMULATIVE", cumulative, (NOW - timedelta(hours=1), NOW))[0] is None
    assert _aggregate(
        "DELTA", overlap, (NOW - timedelta(hours=1), NOW), unit="1/s",
    )[0] is None
    partial = [
        {"interval": {
            "startTime": "2026-10-15T19:00:00Z",
            "endTime": "2026-10-15T19:01:00Z",
        }, "value": {"int64Value": "1"}},
        {"interval": {
            "startTime": "2026-10-15T19:02:00Z",
            "endTime": "2026-10-15T19:03:00Z",
        }, "value": {"int64Value": "2"}},
    ]
    value, _, reason = _aggregate(
        "DELTA", partial,
        (datetime(2026, 10, 15, 19, 0, tzinfo=timezone.utc),
         datetime(2026, 10, 15, 19, 3, tzinfo=timezone.utc)),
    )
    assert value == 3 and "Partial DELTA coverage" in reason


@pytest.mark.parametrize(("descriptors", "series", "status"), [
    ([], [], "unsupported"),
    ([{"type": METRIC, "metricKind": "DELTA", "valueType": "INT64"}], [], "no_data"),
])
def test_monitoring_distinguishes_unsupported_metrics_and_empty_series(descriptors, series, status):
    def respond(request):
        if request.url.path.endswith("/metricDescriptors"):
            return httpx.Response(200, json={"metricDescriptors": descriptors})
        return httpx.Response(200, json={"timeSeries": series})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        report = CloudMonitoringReader(
            "project-fixture", lambda: "token", client=client, clock=lambda: NOW,
        ).read()
    assert report.status == status
    assert report.latest_sample_age_seconds is None


def test_live_descriptor_set_does_not_exhaust_reader_budget_on_internal_metrics():
    calls = []
    metrics = [
        f"generativelanguage.googleapis.com/quota/{family}/{leaf}"
        for family in ("generate_content_search_request_usage", "generate_requests_per_model")
        for leaf in ("limit", "usage")
    ]
    metrics.append(
        "generativelanguage.googleapis.com/quota/"
        "generate_requests_per_model_per_day_internal/usage"
    )

    def respond(request):
        calls.append(request)
        if request.url.path.endswith("/metricDescriptors"):
            return httpx.Response(200, json={"metricDescriptors": [
                {"type": metric, "metricKind": "DELTA", "valueType": "INT64"}
                for metric in metrics
            ]})
        return httpx.Response(200, json={"timeSeries": []})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        reader = CloudMonitoringReader(
            "fixture-project", lambda: "fixture-token", client=client, clock=lambda: NOW,
        )
        report = reader.read()
    assert report.status == "no_data"
    assert len(calls) == 9
    assert all("internal" not in str(request.url) for request in calls)


@pytest.mark.parametrize("family", [
    "generate_requests_per_model_per_day_internal",
    "create_file_search_store_requests",
    "map_grounding_request_free_tier",
    "generate_content_search_request_usage_internal",
])
def test_monitoring_does_not_guess_supported_metrics_from_substrings(family):
    assert not CloudMonitoringReader._is_relevant(
        f"generativelanguage.googleapis.com/quota/{family}/usage",
    )


def test_monitoring_marks_stale_samples_unknown_and_keeps_utc_observation_time():
    def respond(request):
        if request.url.path.endswith("/metricDescriptors"):
            return httpx.Response(200, json={
                "metricDescriptors": _fixture("metric_descriptors.json")["metricDescriptors"],
            })
        old = _fixture("time_series.json")["timeSeries"][0]
        old["points"] = [{
            "interval": {
                "startTime": "2026-10-15T18:00:00Z",
                "endTime": "2026-10-15T18:01:00Z",
            },
            "value": {"int64Value": "2"},
        }]
        return httpx.Response(200, json={"timeSeries": [old]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        report = CloudMonitoringReader(
            "project-fixture", lambda: "token", client=client, clock=lambda: NOW,
            max_age=10,
        ).read()
    assert report.status == "stale"
    assert all(item.value is None and item.reason == "Latest sample is stale"
               for item in report.observations)


@pytest.mark.parametrize(("status_code", "expected"), [(401, "permission"), (403, "permission")])
def test_monitoring_permission_errors_are_distinguished(status_code, expected):
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(status_code),
    )) as client:
        report = CloudMonitoringReader(
            "project-fixture", lambda: "token", client=client, clock=lambda: NOW,
        ).read()
    assert report.status == expected
    assert "denied" in report.reason


def test_monitoring_auth_and_timeout_errors_are_distinguished():
    reader = CloudMonitoringReader(
        "project-fixture",
        lambda: (_ for _ in ()).throw(MonitoringReaderError("auth", "ADC unavailable")),
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(500),
        )),
        clock=lambda: NOW,
    )
    assert reader.read().status == "auth"

    with httpx.Client(transport=httpx.MockTransport(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
    )) as client:
        report = CloudMonitoringReader(
            "project-fixture", lambda: "token", client=client, clock=lambda: NOW,
        ).read()
    assert report.status == "timeout"


def test_monitoring_cache_and_dst_windows(monkeypatch):
    monotonic = [100.0]
    requests = []
    monkeypatch.setattr(
        "services.llm.cloud_monitoring.time.monotonic", lambda: monotonic[0],
    )

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"metricDescriptors": []})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        reader = CloudMonitoringReader(
            "project-fixture", lambda: "token", client=client, clock=lambda: NOW,
            cache_ttl=30,
        )
        assert reader.read().status == "unsupported"
        assert reader.read().status == "unsupported"
        assert len(requests) == 1
        monotonic[0] += 31
        reader.read()
        assert len(requests) == 2

    before, _ = monitoring_windows(datetime(2026, 3, 9, 6, 59, tzinfo=timezone.utc))
    after, _ = monitoring_windows(datetime(2026, 3, 9, 7, 0, tzinfo=timezone.utc))
    assert before[0] == datetime(2026, 3, 8, 8, 0, tzinfo=timezone.utc)
    assert after[0] == datetime(2026, 3, 9, 7, 0, tzinfo=timezone.utc)


def test_monthly_telemetry_is_rolling_30_days_not_a_billing_month():
    now = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
    _, rolling = monitoring_windows(now)
    assert rolling == (now - timedelta(days=30), now)


def _allowance(remaining, observed=NOW, verified=True):
    return {"remaining": remaining, "observed_at": observed, "verified": verified}


def test_router_selects_monthly_then_daily_but_stops_on_unknown_or_stale():
    models = {"monthly": "operator-monthly", "daily": "operator-daily"}
    selection = select_search_tier(
        {"monthly": _allowance(101), "daily": _allowance(999)},
        models, NOW, margins={"monthly": 100},
    )
    assert (selection.tier, selection.model) == ("monthly", "operator-monthly")
    selection = select_search_tier(
        {"monthly": _allowance(100), "daily": _allowance(26)},
        models, NOW, margins={"monthly": 100, "daily": 25},
    )
    assert (selection.tier, selection.model) == ("daily", "operator-daily")
    with pytest.raises(SearchAllowanceUnavailable, match="No verified free"):
        select_search_tier(
            {"monthly": _allowance(0), "daily": _allowance(0)},
            models, NOW,
        )
    with pytest.raises(SearchAllowanceUnavailable, match="unknown"):
        select_search_tier(
            {"monthly": {"verified": False, "reason": "monthly unknown"},
             "daily": _allowance(500)},
            models, NOW,
        )
    with pytest.raises(SearchAllowanceUnavailable, match="stale"):
        select_search_tier(
            {"monthly": _allowance(999, NOW - timedelta(hours=1))},
            models, NOW, max_age=60,
        )


@pytest.mark.parametrize(("status_code", "error_type"), [
    (429, RateLimitExceededError), (404, ServiceError), (503, ServiceError),
])
def test_router_mode_does_not_try_model_fallback_on_http_errors(
    monkeypatch, status_code, error_type,
):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status_code, json={"error": {"message": "provider error"}})

    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setenv("GEMINI_API_MODELS", "legacy-a,legacy-b")
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "true")

    class SelectedTier:
        def select_model(self):
            return type("Selection", (), {"model": "operator-model", "tier": "monthly"})()

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        engine = GeminiAPIWebSearchEngine(
            client=client, limiter=DailyUsageLimiter("gemini", 0),
        )
        engine.search_router = SelectedTier()
        with pytest.raises(error_type):
            engine.ask("Question")
    assert len(calls) == 1
    assert calls[0].url.path.endswith("/models/operator-model:generateContent")


def test_router_mode_does_not_try_model_fallback_after_timeout(monkeypatch):
    calls = []

    def timeout(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setenv("GEMINI_API_MODELS", "legacy-a,legacy-b")
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_TIMEOUT", "1")

    class SelectedTier:
        def select_model(self):
            return type("Selection", (), {"model": "operator-model", "tier": "daily"})()

    with httpx.Client(transport=httpx.MockTransport(timeout)) as client:
        engine = GeminiAPIWebSearchEngine(
            client=client, limiter=DailyUsageLimiter("gemini", 0),
        )
        engine.search_router = SelectedTier()
        with pytest.raises(ServiceTimeoutError, match="timed out"):
            engine.ask("Question")
    assert len(calls) == 1


def test_router_unknown_blocks_before_gemini_request(monkeypatch):
    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "true")
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: calls.append(request),
    )) as client:
        engine = GeminiAPIWebSearchEngine(
            client=client, limiter=DailyUsageLimiter("gemini", 0),
        )
        with pytest.raises(SearchAllowanceUnavailable):
            engine.ask("Question")
    assert calls == []


def test_strict_router_does_not_fallback_to_another_provider(monkeypatch):
    calls = []

    class Primary:
        def ask(self, question):
            calls.append("primary")
            raise ServiceTimeoutError("uncertain send result")

    class Fallback:
        def ask(self, question):
            calls.append("fallback")
            return "fallback answer"

    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "true")
    monkeypatch.setenv("WEB_SEARCH_FALLBACK", "fixture_fallback")
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "gemini", Primary)
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "fixture_fallback", Fallback)
    with pytest.raises(ServiceTimeoutError):
        from services.llm import web_search_factory

        web_search_factory("gemini").ask("Question")
    assert calls == ["primary"]
