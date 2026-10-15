"""Read-only Cloud Monitoring telemetry for Gemini API quota metrics."""

import os
import time
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx


MONITORING_SCOPE = "https://www.googleapis.com/auth/monitoring.read"
MONITORING_URL = "https://monitoring.googleapis.com/v3"
PACIFIC = ZoneInfo("America/Los_Angeles")


class MonitoringReaderError(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class MetricObservation:
    metric_type: str
    metric_kind: str
    value_type: str
    unit: str
    description: str
    aggregation: str
    value: int | float | None
    observed_at: datetime | None
    dimensions: dict
    descriptor_labels: tuple[str, ...]
    point_count: int
    reason: str | None = None


@dataclass(frozen=True)
class MonitoringReport:
    status: str
    project_id: str | None
    observed_at: datetime
    daily_window: tuple[datetime, datetime]
    monthly_window: tuple[datetime, datetime]
    observations: tuple[MetricObservation, ...] = ()
    reason: str | None = None
    source: str = "Google Cloud Monitoring"
    scope: str = "GCP project"

    @property
    def latest_sample_age_seconds(self) -> float | None:
        samples = [item.observed_at for item in self.observations if item.observed_at]
        if not samples:
            return None
        return max(0.0, (self.observed_at - max(samples)).total_seconds())


def monitoring_windows(now: datetime) -> tuple[tuple[datetime, datetime], tuple[datetime, datetime]]:
    """Return Pacific calendar-day and rolling-30-day telemetry windows."""
    if now.utcoffset() is None:
        raise ValueError("Monitoring clock must return a timezone-aware datetime")
    now = now.astimezone(timezone.utc)
    local_now = now.astimezone(PACIFIC)
    local_start = datetime.combine(local_now.date(), datetime.min.time(), tzinfo=PACIFIC)
    return (
        (local_start.astimezone(timezone.utc), now),
        (now - timedelta(days=30), now),
    )


def _timestamp(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None


def _numeric_value(value: dict) -> int | float | None:
    if not isinstance(value, dict):
        return None
    raw = value.get("int64Value")
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError, OverflowError):
            return None
    raw = value.get("doubleValue")
    if raw is not None:
        try:
            number = float(raw)
            return number if math.isfinite(number) else None
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def _aggregate(
    metric_kind: str, points: list[dict], window: tuple[datetime, datetime], unit: str = "",
):
    if not isinstance(metric_kind, str) or not isinstance(points, list):
        return None, None, "Invalid metric kind or point collection"
    parsed = []
    for point in points:
        if not isinstance(point, dict):
            continue
        interval = point.get("interval", {})
        if not isinstance(interval, dict):
            continue
        end = _timestamp(interval.get("endTime"))
        start = _timestamp(interval.get("startTime"))
        value = _numeric_value(point.get("value", {}))
        if end and value is not None and window[0] <= end <= window[1]:
            parsed.append((end, start, value))
    parsed.sort(key=lambda item: item[0])
    if not parsed:
        return None, None, "No numeric samples in the requested window"
    kind = metric_kind.upper()
    if kind == "GAUGE":
        return parsed[-1][2], parsed[-1][0], None
    if kind == "DELTA":
        normalized_unit = unit.lower().replace(" ", "")
        if "/s" in normalized_unit or "s^-1" in normalized_unit or "s-1" in normalized_unit:
            return None, parsed[-1][0], "DELTA rate samples are not summed as totals"
        if any(start is None or start < window[0] or end > window[1]
               for end, start, _ in parsed):
            return None, parsed[-1][0], "A DELTA sample crosses the requested window"
        if any(
            parsed[index][1] < parsed[index - 1][0]
            for index in range(1, len(parsed))
        ):
            return None, parsed[-1][0], "Overlapping DELTA intervals are ambiguous"
        gap = any(
            parsed[index][1] > parsed[index - 1][0]
            for index in range(1, len(parsed))
        )
        partial = gap or parsed[0][1] != window[0] or parsed[-1][0] != window[1]
        reason = (
            "Partial DELTA coverage; value includes only complete returned intervals"
            if partial else None
        )
        return sum(item[2] for item in parsed), parsed[-1][0], reason
    if kind == "CUMULATIVE":
        if len(parsed) < 2:
            return None, parsed[-1][0], "CUMULATIVE metric needs two samples"
        if parsed[0][0] != window[0]:
            return None, parsed[-1][0], "CUMULATIVE metric has no baseline at the window start"
        delta = parsed[-1][2] - parsed[0][2]
        if delta < 0:
            return None, parsed[-1][0], "CUMULATIVE value reset inside the window"
        return delta, parsed[-1][0], None
    return None, parsed[-1][0], f"Unsupported metric kind: {metric_kind}"


class _ADCTokenProvider:
    def __init__(self) -> None:
        self.credentials = None

    def __call__(self) -> str:
        try:
            import google.auth
            from google.auth.transport.requests import Request

            if self.credentials is None:
                self.credentials, _ = google.auth.default(scopes=[MONITORING_SCOPE])
            if not self.credentials.valid:
                self.credentials.refresh(Request())
            if not self.credentials.token:
                raise ValueError("ADC did not provide an access token")
            return self.credentials.token
        except ImportError as exc:
            raise MonitoringReaderError(
                "auth", "google-auth is unavailable; install project requirements"
            ) from exc
        except Exception as exc:
            raise MonitoringReaderError(
                "auth", f"Application Default Credentials unavailable ({type(exc).__name__})"
            ) from None


class CloudMonitoringReader:
    """Fetch descriptor-backed Gemini quota telemetry without changing cloud state."""

    def __init__(
        self, project_id: str | None, token_provider=None, client=None, clock=None,
        cache_ttl: float = 60, max_age: float = 900, max_pages: int = 10,
        max_requests: int = 10, request_timeout: float = 3,
    ) -> None:
        self.project_id = (project_id or "").strip() or None
        self.token_provider = token_provider or _ADCTokenProvider()
        self.client = client
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.cache_ttl = max(0.0, cache_ttl)
        self.max_age = max(0.0, max_age)
        self.max_pages = max_pages
        self.max_requests = max_requests
        self.request_timeout = request_timeout
        self._request_count = 0
        self._cached_at = 0.0
        self._cached_report: MonitoringReport | None = None

    @classmethod
    def from_env(cls) -> "CloudMonitoringReader":
        def number(name: str, default: float) -> float:
            try:
                value = float(os.getenv(name, str(default)))
            except ValueError:
                raise ValueError(f"{name} must be a non-negative number") from None
            if value < 0 or value == float("inf") or value != value:
                raise ValueError(f"{name} must be a non-negative number")
            return value

        return cls(
            os.getenv("GEMINI_MONITORING_PROJECT_ID"),
            cache_ttl=number("GEMINI_MONITORING_CACHE_SECONDS", 60),
            max_age=number("GEMINI_MONITORING_MAX_AGE_SECONDS", 900),
        )

    def read(self, force: bool = False) -> MonitoringReport:
        now = self.clock().astimezone(timezone.utc)
        daily, monthly = monitoring_windows(now)
        if not self.project_id:
            return MonitoringReport(
                "unconfigured", None, now, daily, monthly,
                reason="Set GEMINI_MONITORING_PROJECT_ID to enable read-only telemetry",
            )
        if (not force and self._cached_report is not None
                and time.monotonic() - self._cached_at <= self.cache_ttl):
            return self._cached_report
        self._request_count = 0
        try:
            descriptors = self._list_descriptors()
            relevant = [
                descriptor for descriptor in descriptors
                if self._is_relevant(descriptor.get("type", ""))
            ]
            if not relevant:
                report = MonitoringReport(
                    "unsupported", self.project_id, now, daily, monthly,
                    reason="No matching Gemini quota metric descriptors were returned",
                )
            else:
                observations = []
                for descriptor in relevant:
                    for window_name, window in (("daily", daily), ("rolling_30d", monthly)):
                        for series in self._list_series(descriptor["type"], window):
                            observations.append(self._observation(
                                descriptor, series, window, window_name,
                            ))
                if not observations:
                    report = MonitoringReport(
                        "no_data", self.project_id, now, daily, monthly,
                        reason="Matching descriptors exist, but no time series were returned",
                    )
                else:
                    usable = [item for item in observations if item.value is not None]
                    if not usable and any(
                        item.reason == "Latest sample is stale" for item in observations
                    ):
                        report = MonitoringReport(
                            "stale", self.project_id, now, daily, monthly,
                            tuple(observations), "All returned metric samples are stale",
                        )
                        self._cached_report = report
                        self._cached_at = time.monotonic()
                        return report
                    report = MonitoringReport(
                        "ok", self.project_id, now, daily, monthly, tuple(observations),
                    )
        except MonitoringReaderError as exc:
            report = MonitoringReport(
                exc.kind, self.project_id, now, daily, monthly, reason=str(exc),
            )
        self._cached_report = report
        self._cached_at = time.monotonic()
        return report

    @staticmethod
    def _is_relevant(metric_type: str) -> bool:
        if not isinstance(metric_type, str):
            return False
        if not metric_type.startswith("generativelanguage.googleapis.com/quota/"):
            return False
        family, _, leaf = metric_type.removeprefix(
            "generativelanguage.googleapis.com/quota/"
        ).partition("/")
        return family in {
            "generate_content_search_request_usage", "generate_requests_per_model",
        } and leaf in {"usage", "limit"}

    def _request_json(self, path: str, params: dict) -> dict:
        if self._request_count >= self.max_requests:
            raise MonitoringReaderError(
                "error", "Cloud Monitoring request budget exceeded",
            )
        self._request_count += 1
        try:
            token = self.token_provider()
            if not token:
                raise MonitoringReaderError("auth", "Application Default Credentials returned no token")
            if self.client is not None:
                response = self.client.get(
                    f"{MONITORING_URL}{path}", params=params,
                    headers={"Authorization": "Bearer " + token},
                    timeout=self.request_timeout,
                )
            else:
                with httpx.Client(timeout=self.request_timeout) as client:
                    response = client.get(
                        f"{MONITORING_URL}{path}", params=params,
                        headers={"Authorization": "Bearer " + token},
                    )
        except MonitoringReaderError:
            raise
        except httpx.TimeoutException:
            raise MonitoringReaderError("timeout", "Cloud Monitoring request timed out") from None
        except httpx.RequestError:
            raise MonitoringReaderError("connection", "Cloud Monitoring is unreachable") from None
        if response.status_code in {401, 403}:
            raise MonitoringReaderError(
                "permission", f"Cloud Monitoring access denied (HTTP {response.status_code})"
            )
        if response.status_code == 404:
            raise MonitoringReaderError("unsupported", "Cloud Monitoring project or metric not found")
        if response.status_code >= 400:
            raise MonitoringReaderError(
                "error", f"Cloud Monitoring returned HTTP {response.status_code}"
            )
        try:
            body = response.json()
        except ValueError:
            raise MonitoringReaderError("error", "Cloud Monitoring returned invalid JSON") from None
        if not isinstance(body, dict):
            raise MonitoringReaderError("error", "Cloud Monitoring returned an invalid response")
        return body

    def _paged(self, path: str, params: dict, key: str) -> list[dict]:
        results, page_token = [], None
        for _ in range(self.max_pages):
            page_params = {**params}
            if page_token:
                page_params["pageToken"] = page_token
            body = self._request_json(path, page_params)
            values = body.get(key, [])
            if not isinstance(values, list):
                raise MonitoringReaderError("error", f"Invalid {key} in Cloud Monitoring response")
            results.extend(item for item in values if isinstance(item, dict))
            page_token = body.get("nextPageToken")
            if not page_token:
                return results
        raise MonitoringReaderError("error", "Cloud Monitoring pagination exceeded its safety limit")

    def _list_descriptors(self) -> list[dict]:
        project = quote(self.project_id, safe="")
        return self._paged(
            f"/projects/{project}/metricDescriptors",
            {"filter": 'metric.type = starts_with("generativelanguage.googleapis.com/quota/")',
             "pageSize": 1000},
            "metricDescriptors",
        )

    def _list_series(self, metric_type: str, window: tuple[datetime, datetime]) -> list[dict]:
        project = quote(self.project_id, safe="")
        return self._paged(
            f"/projects/{project}/timeSeries",
            {
                "filter": f'metric.type = "{metric_type}"',
                "interval.startTime": window[0].isoformat().replace("+00:00", "Z"),
                "interval.endTime": window[1].isoformat().replace("+00:00", "Z"),
                "pageSize": 1000,
            },
            "timeSeries",
        )

    def _observation(self, descriptor: dict, series: dict, window, window_name: str):
        metric_type = descriptor.get("type", "")
        metric_kind = descriptor.get("metricKind") or "METRIC_KIND_UNSPECIFIED"
        value_type = descriptor.get("valueType") or "VALUE_TYPE_UNSPECIFIED"
        unit = descriptor.get("unit") or ""
        points = series.get("points", [])
        if not isinstance(points, list):
            points = []
        value, observed_at, reason = _aggregate(
            metric_kind, points, window, unit,
        )
        metric = series.get("metric", {})
        resource = series.get("resource", {})
        if not isinstance(metric, dict):
            metric = {}
        if not isinstance(resource, dict):
            resource = {}
        metric_labels = metric.get("labels", {})
        resource_labels = resource.get("labels", {})
        if not isinstance(metric_labels, dict):
            metric_labels = {}
        if not isinstance(resource_labels, dict):
            resource_labels = {}
        labels = descriptor.get("labels", [])
        if not isinstance(labels, list):
            labels = []
        dimensions = {
            "window": window_name,
            "metric_labels": metric_labels,
            "resource_type": resource.get("type"),
            "resource_labels": resource_labels,
        }
        if observed_at and (self.clock().astimezone(timezone.utc) - observed_at).total_seconds() > self.max_age:
            value = None
            reason = "Latest sample is stale"
        return MetricObservation(
            metric_type=metric_type,
            metric_kind=metric_kind,
            value_type=value_type,
            unit=unit,
            description=descriptor.get("description") or "",
            aggregation=metric_kind.lower(),
            value=value,
            observed_at=observed_at,
            dimensions=dimensions,
            descriptor_labels=tuple(
                label.get("key", "") for label in labels
                if isinstance(label, dict) and label.get("key")
            ),
            point_count=len(series.get("points", [])),
            reason=reason,
        )

    def search_allowances(self):
        """Return explicit UNKNOWNs; quota telemetry is not proof of free Search credits."""
        report = self.read()
        reason = (
            "Cloud Monitoring quota usage/limit metrics do not establish the free Search "
            "allowance or its billing window; remaining free grounding allowance is UNKNOWN"
        )
        if report.status != "ok":
            reason += f" ({report.status}: {report.reason or 'no observation'})"
        return {
            "monthly": {
                "verified": False, "remaining": None, "reason": reason,
                "observed_at": report.observed_at,
            },
            "daily": {
                "verified": False, "remaining": None, "reason": reason,
                "observed_at": report.observed_at,
            },
        }


_reader_cache_key: tuple | None = None
_reader_cache_value: CloudMonitoringReader | None = None


def default_monitoring_reader() -> CloudMonitoringReader:
    global _reader_cache_key, _reader_cache_value
    reader = CloudMonitoringReader.from_env()
    key = (reader.project_id, reader.cache_ttl, reader.max_age)
    if key != _reader_cache_key:
        _reader_cache_key, _reader_cache_value = key, reader
    return _reader_cache_value
