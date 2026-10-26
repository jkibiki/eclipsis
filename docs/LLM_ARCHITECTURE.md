# Pluggable LLM and web search MVP

```text
authorized private Telegram /ask QUESTION
  → web_search_factory() → Gemini API (or explicitly selected browser provider)
  → llm_factory() → Ollama (or LM Studio)
  → plain-text Telegram messages
```

`services/llm/base.py` defines synchronous abstract contracts:
`WebSearchEngine.ask(question: str) -> str` and
`LocalLLMService.format_response(text: str, prompt: str) -> str`.
Adapters return nonempty text or raise `ServiceError(message, kind)`. Error
categories include configuration, auth, connection, timeout, HTTP, response and
OOM. Timeout, auth, connection, OOM and invalid input use typed subclasses
(`ServiceTimeoutError`, `AuthenticationError`, `ServiceConnectionError`,
`OutOfMemoryError`, `InvalidInputError`) that also inherit the matching builtin;
see [ERROR_HANDLING.md](ERROR_HANDLING.md) for notifications, retries and
`bot_errors.log`. They never execute model output or mutate portfolio/watchlist state.
The future structured analyst contracts in `briefing/` remain separate.

## Configuration and fallback

Copy `.env.example` to `.env`; never commit credentials or browser profiles.
Restart the bot after changes. Factories use explicit registries, not arbitrary
imports from environment values.

| Setting | Meaning/default |
|---|---|
| `WEB_SEARCH_ENGINE` | `gemini` (API, default), `gemini_browser` (legacy Selenium), or `copilot` |
| `GEMINI_API_KEY` | Required Gemini API key, read from the environment |
| `ECLIPSIS_PROMPTS_FILE` | Optional prompt TOML path; empty uses `config/prompts.toml`. Relative paths resolve from the project root. Content reloads on each query; changing the environment path requires a service restart |
| `GEMINI_API_MODELS`, `GEMINI_API_TIMEOUT` | Operator configuration: only `gemini-3.1-flash-lite`, no automatic 3.8 backup. The adapter still supports explicitly supplied lists for diagnostics. Router mode uses explicit tier overrides; research timeout per model is 30 seconds |
| `GEMINI_API_GOOGLE_SEARCH` | Google Search grounding (`false` by default); explicitly enabling Search may incur charges, and token generation may also be billable |
| `GEMINI_SEARCH_30D_LIMIT` | Local rolling 30-day protection budget: default/max 4000, 20% below the operator's reference 5000; not a verified provider allowance. Cannot be disabled with 0 |
| `GEMINI_SEARCH_RESERVATION` | Units reserved atomically before each Search-enabled attempt: default 3, between 1 and the local limit |
| `GEMINI_API_DAILY_LIMIT` | Max Gemini HTTP requests per Pacific day, resetting at midnight `America/Los_Angeles` (PST/PDT, DST-aware), matching [Google RPD limits](https://ai.google.dev/gemini-api/docs/rate-limits). Default `100`, `0` = no limit. Every model attempt and retry counts. Counted atomically in the `api_usage` table (needs `DATABASE_URL` reachable from the bot); if the database is unavailable, requests are rejected |
| `GEMINI_SEARCH_ROUTER_ENABLED` | Strict search-allowance router (`false` by default). Requires explicit Search opt-in; current Monitoring quota metrics do not prove remaining free Search allowance, so routed `/ask` requests are blocked as UNKNOWN |
| `GEMINI_MONITORING_PROJECT_ID` | Optional GCP project for read-only telemetry used by strict routing; ADC is used, never the Gemini API key. `/quota` does not read or display Monitoring |
| `GEMINI_MONITORING_CACHE_SECONDS`, `GEMINI_MONITORING_MAX_AGE_SECONDS` | Bounded Monitoring cache (60 s) and freshness threshold (900 s) |
| `GEMINI_SEARCH_MONTHLY_MODEL` | Operator-selected Gemini 3+ monthly-pool model ID; blank until explicitly configured |
| `GEMINI_SEARCH_MONTHLY_MARGIN` | Margin in the verified monthly allowance's own units (100); not a hard zero-overage guarantee |
| `WEB_SEARCH_FALLBACK` | Optional alternative; browser providers are never used as fallbacks |
| `GEMINI_HEADLESS`, `GEMINI_TIMEOUT`, `GEMINI_PROFILE_DIR` | Legacy Gemini browser settings; not used by the API |
| `COPILOT_HEADLESS`, `COPILOT_TIMEOUT`, `COPILOT_PROFILE_DIR` | Consumer Copilot browser settings |
| `CHROMIUM_BINARY`, `CHROMEDRIVER_PATH` | Optional legacy browser paths; otherwise detected on PATH |
| `LOCAL_LLM_ENGINE` | `none` (default), `ollama`, or `lm_studio` |
| `LOCAL_LLM_FALLBACK` | Optional alternative local adapter |
| `TELEGRAM_INTENT_LOCAL_TIMEOUT` | Local intent interpreter timeout, default 15 seconds; does not change other formatting calls |
| `TELEGRAM_INTENT_GEMINI_MODEL`, `TELEGRAM_INTENT_GEMINI_TIMEOUT` | One intent-only fallback to `gemini-3.1-flash-lite`, default 15 seconds. Explicitly disables Search/router per instance and records `intent_parse` in the usage ledger |
| `OLLAMA_HOST`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT` | `http://localhost:11434`, `llama3.1:8b`, 60 seconds |
| `LM_STUDIO_HOST`, `LM_STUDIO_MODEL`, `LM_STUDIO_TIMEOUT` | `http://localhost:1234`, `local-model`, 60 seconds |
| `LOG_LEVEL`, `LOG_FORMAT`, `LOG_DIR` | INFO, json (or text), ./logs |

Model selection is independent of the adapter: to use Mistral in Ollama, pull
the model and set `OLLAMA_MODEL=mistral:7b`. Set the LM Studio model ID to one
served by its OpenAI-compatible local server. Keep local endpoints private.
The default Llama model is 8B; `llama2:7b-chat-q4_K_M` is a configurable 7B
alternative, not Llama 8B. Pi speed and memory requirements must be measured.

Search failures return a safe unavailability message, not fabricated results.
Gemini API failures, including quota/rate limits, are reported without switching
to Selenium. Other cross-provider fallback is **opt-in** because it sends the
question to another provider. No adapter blindly retries an already submitted
question. Local
failures try the configured local fallback, then return the original web answer,
with warnings in `llm.log`. Unsupported names follow the same fallback rules.

### Operator-editable prompts

All static input instructions for the active Gemini API/daily path live in
[config/prompts.toml](../config/prompts.toml), under `[prompts]`.
`daily_research` is the per-instrument research instruction with required
`$context_json`; `gemini_request` is the shared date/Telegram-style wrapper
with required `$current_date` and `$question`. `/ask` uses that wrapper with
the user's own question. The operator can edit either text without changing
Python or restarting the bot; templates reload on every generation attempt.
There is no extra LLM call for templating and no hidden hardcoded fallback.

Templates use `string.Template`, not Python evaluation. Use `$$` for a literal
dollar sign. Replacement values are not expanded recursively. TOML is UTF-8,
including BOM. Missing/empty templates, invalid TOML or wrong placeholders
fail closed before HTTP and before reserving token/Search attempt counters.
Dynamic dates and instrument context are still supplied by code; output
warnings/disclaimers are not model input and remain application logic.
For overrides independent of repository updates, set `ECLIPSIS_PROMPTS_FILE`
to a separate file with the same structure. Restart only after changing the
environment path, not after editing the chosen file. Do not store secrets
in prompt templates. Detailed editing instructions:
[DAILY_BRIEF_CONTRACT.md](DAILY_BRIEF_CONTRACT.md#edycja-promptu).

### Persistent usage and rolling Search protection (2026-10-17)

`services/llm/usage_ledger.py` writes one `gemini_usage_events` row per
reserved attempt, regardless of ordinary logging settings. It records UTC
start/completion, requested model and returned version, correlation ID,
purpose (`ask`, `instrument_lookup`, `daily_briefing`, or `legacy`), whether an
HTTP attempt was sent, status, HTTP status, error kind, latency and nullable
input/output/thinking/total/cached token counts. Fallbacks have separate rows.
No question, answer, query string or credential is stored in this ledger.
Missing counts remain NULL, not an invented zero. Usage is retained even if
the answer is malformed. Existing rows migrate to purpose `legacy`; successes
and rows with an HTTP status are backfilled as sent. Older failures without an
HTTP status remain explicitly unknown. Future purpose identifiers are
lowercase ASCII labels up to 40 characters.

`/quota` keeps the daily API limit global and additionally reports sent HTTP
attempts, observed Search queries and estimates grouped by purpose over the
rolling 30-day ledger. The grouped event data explains usage; it does not split
or increase the shared daily/rolling limits.

`output_tokens` is the visible `candidatesTokenCount`, separate from
`thinking_tokens`. The October 16 billing matched visible output plus reported
thinking for all thinking models. Never add input to a billing output SKU.
The ledger does not estimate PLN or assume permanent token prices.

The synchronous Gemini adapter also exposes `last_response_metadata` after a
successful attempt: event ID, requested/returned model, usage and grounding
counts only, never query strings or question/answer content. It is cleared
before each model attempt. The manual briefing v2 labels Search confirmed only
with positive queries/chunks; enabling the tool and printing URLs is not
grounding evidence. Missing metadata now produces an explicit warning for
that instrument, not a block on other instruments or Telegram delivery.
Unknown metadata still retains the Search reservation; no retry or refund
of consumed tokens occurs. The model returns prose, and Python wraps it for
storage and sends each instrument separately, without another LLM/Ollama call.
Neither grounding nor formatting verifies the market claims themselves.

The closest available per-response Search proxy is the number of
`groundingMetadata.webSearchQueries`. October 16 billing was 36 versus 30
queries in recorded tests, with no established explanation for the extra 6.
The local budget charges the exact observed query count for a successful
Search-enabled response with valid metadata, including an explicit zero.
There is no per-query markup: the 4000 limit versus the operator's reference
5000 already provides the safety margin. Metadata remains a proxy, not proof
of billed usage.

Before sending, it reserves 3 units by default. Unknown metadata, timeouts,
HTTP failures and process crashes retain that reservation; errors with more
observed queries can increase it. For failed responses with known queries,
only the difference up to the reservation is estimated; observed queries
are not counted twice. A definitely unsent attempt releases the reservation.
The estimate of 3 was selected by the operator on October 18 from 16 responses with known
metadata (37 queries, range 1-3) and billing of 36 units across the 13
successful October 16 calls. This small sample is not an upper-bound guarantee.
Admission requires used + reservation <= 4000. Settlement records actual
proxy usage even if it exceeds the reservation, and subsequent calls block.
There is no provider-enforced query fan-out bound: one call can overshoot the
local limit, and external clients or different billing semantics can also
cause overage. This is not a hard provider spending cap or a zero-charge guarantee.

All models/processes using this database share the same budget. An upsert on
the `api_usage` guard row (`gemini_search_ledger_lock`, day 1970-01-01)
serializes reservation/settlement on PostgreSQL and SQLite. The window is
`(now - 30 days, now]`, not a calendar month; future-dated rows are also
counted conservatively after a clock rollback. History is not deleted.
Database failures and budget errors block sending and cannot trigger model
or provider fallback. The existing Pacific-day HTTP limit remains separate.
This local protection works with the strict allowance router disabled;
enabling that router still blocks UNKNOWN independently.

Read metadata without generating an answer:

```bash
.venv/bin/python -m scripts.llm_usage_report --days 30
```

JSON contains the rolling budget and daily UTC aggregates of API events by
model, source and status. Token sums cover known values only;
`*_known_events` exposes metadata coverage. `billing_baseline` rows are
archival only: excluded from the budget, admission checks and daily reports,
without deleting their history. The operator supplies billing periodically
to Copilot for comparison, not for adding to the application counters.
`observed_queries` (API metadata, not billing) plus `estimated_units`
(unknown outcomes and outstanding reserves) is `used` in the snapshot and
`search_units` in daily aggregates. There is no `billed_units` report field.
Raw `search_queries` and token metadata remain unchanged in daily reports.
Existing rows are evaluated using the current reservation and raw query counts
when reporting and admitting calls, without rewriting historical evidence:
old 32-unit reservations and the old 20% markup do not inflate the new budget.
The stored `search_units` field is no longer an authoritative aggregate for
direct SQL reports; use the ledger report to apply the current policy.
`/quota` uses Polish sections for Search, the separate Pacific-day API
counter/model, an HTML monospace purpose table and configuration, without
constructing or reading Monitoring. Strict routing can still use Monitoring
independently; it does not replace local counters or establish the provider's
remaining free allowance. Updating this policy does not reconcile billing.

On Pi, `deploy/92-gemini-usage.conf` is installed as a user-systemd drop-in
with mode 0600. It selects the two models, disables cross-provider fallback,
keeps the strict router disabled and sets limit/reservation to 4000/3.
Deploying the code also requires updating the installed drop-in and restarting
the service; an existing `GEMINI_SEARCH_RESERVATION=32` overrides the new default.
The existing Search opt-in drop-in remains separate. systemd settings override
the private `.env`; standalone CLI generation must explicitly use the chosen
models rather than assuming it inherits the service environment.

An explicit, idempotent historical import was applied once on October 17:

```bash
.venv/bin/python -m scripts.llm_usage_report \
   --baseline-key billing-20261015-16 --baseline-units 49 \
   --baseline-observed-at 2026-10-17T00:00:00+00:00
```

Those 49 billed units (13 + 36) consume exactly 49 budget units under the
October 18 policy (formerly 59 with the removed markup).
The import timestamp is a conservative snapshot date, not the date of the
original searches: all 49 remain in the local window until November 16 UTC.
It has no fabricated historical token counts. Do not import overlapping
billing periods or add billing totals on top of already recorded API usage.
Existing earlier HTTP attempts are not proof of Search use; unknown older
activity and billing ingestion delays remain outside this confirmed baseline.

### Read-only Cloud Monitoring and search allowance routing

`/quota` reports the persistent local HTTP-attempt counter separately from raw
project-level Cloud Monitoring observations. The reader discovers metric
descriptors, preserves resource/metric labels, paginates descriptors and time
series, and respects DELTA, GAUGE, and CUMULATIVE sample semantics without
summing gauges or overlapping label dimensions. Partial DELTA coverage is marked
as partial, and a CUMULATIVE sample without a window-start baseline is UNKNOWN.
Each displayed observation names its window (`daily` or `rolling_30d`); the
report shows at most six series/windows and explicitly reports omissions.
Long `/quota` reports are split across Telegram messages, not silently truncated.
It is telemetry only: a quota
`limit` is not treated as the free Google Search allowance. Current official
evidence available to this implementation does not establish that the candidate
Gemini quota metrics expose the free Search allowance or its reset/billing
window. Therefore `/quota` reports free remaining as **UNKNOWN**, and enabling
the router makes `/ask` fail closed before sending a request. It does not
activate billing or Google Search.

If Google documents and exposes semantically matching allowance data, the router
policy selects one explicitly configured Gemini 3+ monthly-pool model.
There is no daily Search pool or generation-2 fallback. Unknown,
stale, ambiguous, or unavailable required data blocks instead of falling back
to the legacy model list. Strict mode makes one provider/model attempt and
disables generic transient retry/provider fallback to avoid duplicate charges
or silently changing providers. A 429 is never evidence that free allowance was
exhausted. These allowances are project-level and can be consumed by other
clients. Monitoring delay, concurrent use, and variable search activity per
generation mean margins cannot guarantee zero paid usage.
The local counter and remote metric values are deliberately not reconciled:
local values count outbound generation HTTP attempts, while Monitoring metric
units and dimensions have not been proven equivalent to Search allowance units.
Request metadata from individual responses is also not treated as account-level
billing truth.

The Monitoring reader uses ADC with the read-only
`https://www.googleapis.com/auth/monitoring.read` scope. On the Pi, configure
ADC for the intended project, enable Cloud Monitoring only if authorized, and
grant only `monitoring.metricDescriptors.list` and
`monitoring.timeSeries.list` (for example via an appropriately scoped Monitoring
Viewer role). No quota, billing, or IAM settings are modified. Never put ADC
keys/tokens in `.env`, source control, or logs.

The read-only REST calls are:

```text
GET https://monitoring.googleapis.com/v3/projects/{project_id}/metricDescriptors
    ?filter=metric.type%20%3D%20starts_with(...)
GET https://monitoring.googleapis.com/v3/projects/{project_id}/timeSeries
    ?filter=metric.type%20%3D%20%22{metric_type}%22
    &interval.startTime={RFC3339}&interval.endTime={RFC3339}
GET https://serviceusage.googleapis.com/v1beta1/projects/{project_number}/services/generativelanguage.googleapis.com/consumerQuotaMetrics
```

This implementation calls the first two Cloud Monitoring methods and follows
their `nextPageToken` values. It does not call Service Usage: that API describes
consumer quota metrics/limits, not proof of remaining free Search billing
allowance. The metric names `quota/generate_requests_per_model/{usage,limit}`
and `quota/generate_content_search_request_usage/{usage,limit}` are treated only
as discovery candidates; their presence, labels, and meaning must come from
runtime descriptors and are not assumed. Only these exact two metric families
are queried. Substring matches such as
`generate_requests_per_model_per_day_internal` or File Search quotas are not
supported: the former exhausted the bounded reader request budget on the live
project. Four supported descriptors require nine HTTP requests for two windows,
within the default budget of ten (pagination remains bounded).
The redacted illustrative API-shape
fixtures are in `tests/fixtures/cloud_monitoring/`; they are not captured
production metrics.

#### Live discovery, 2026-10-15

Read-only ADC-authenticated curl calls on the Pi returned 146
`generativelanguage` descriptors and 86 Service Usage quota metrics. Results
are project-specific observations, not portable defaults:

| Evidence | Observed value | Meaning / limitation |
|---|---|---|
| `generate_content_search_request_usage/limit`, model `gemini-3`, `SearchRequestUsage` | `9223372036854775807` | No useful finite Search usage ceiling; not free credits |
| Same family's DELTA `/usage` | 3 complete returned intervals, each value 1 | Sparse request telemetry; not a count of all billable search queries |
| Service Usage `generate_content_search_request_usage` | unit `1/d/{project}/{model}`, effective limit `-1` | Unlimited quota; not a monthly free allowance |
| Service Usage `generate_content_search_request_free` | 1500/day for `gemini-2.0` and `gemini-2.5`; `gemini-3` bucket has no numeric limit fields | Do not apply the family/default bucket to Gemini 3 or infer a usable limit from missing fields |
| Service Usage `generate_content_search_request_paid` | `gemini-3`: 1500/day | Paid-tier daily technical quota, not proof of 1500 free uses |
| Service Usage `search_grounding_request_per_project_per_day_free_tier` | `-1` | The words "free tier" do not make an unlimited quota a free billing balance |
| `generate_requests_per_model/limit`, `gemini-3.6-flash` | 1000 RPM | Paid generation rate quota, separate from Search |
| Service Usage generation free-tier requests | `gemini-3.6-flash`: 5 RPM / 20 RPD; `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`: 15 RPM / 500 RPD | Free-tier generation limits, not Search credits or evidence that this billing-enabled project uses the free tier |
| Service Usage generation free-tier input tokens | 250000 TPM for each of the three configured models | Input-token rate quota, not output tokens or a monthly Search pool |

No monthly Search allowance metric was found in either returned inventory.
The official [Search pricing explanation](https://ai.google.dev/gemini-api/docs/google-search#pricing)
on that date describes 5000 free search queries/month shared across Gemini 3+
models, then $14/1000 queries, with token generation priced separately. One
prompt can run multiple searches. The earlier Nikkei probe had four queries
but only one interval-count increment in the Search usage metric. Do not
calculate `5000 - sum(SearchRequestUsage)` or treat rolling 30 days as the
billing month. `search_allowances()` deliberately still returns UNKNOWN for
the monthly pool; it does not yet implement a billable-query/billing-window mapper.

Cloud Billing's read-only `projects.getBillingInfo` returned
`billingEnabled=true` for the inspected project. Billing was already enabled;
the discovery did not change billing, quotas, APIs, or IAM and did not send a
new Gemini generation request.

Follow-up discovery at 23:36 CEST queried `metricDescriptors` separately with
`metric.type = has_substring("search")` and
`metric.type = has_substring("grounding")`. Monitoring rejects OR between these
two metric-type restrictions (HTTP 400); use separate queries and deduplicate
by metric type. Across services 236 matching descriptors were returned, but
only nine belonged to Gemini Developer API: the three Search usage
`{exceeded,limit,usage}` descriptors and six Maps grounding descriptors
(`map_grounding_request_{free_tier,paid}/{exceeded,limit,usage}`). Maps are not
Google Search. Time series were read for all nine in a 30-day discovery window;
the successful pass used 14 HTTP requests, all 200, including three generic
`serviceruntime` queries restricted to the Gemini service.

Exact Search series and samples from that pass:

- `generativelanguage.googleapis.com/quota/generate_content_search_request_usage/usage`:
  DELTA/INT64, `model=gemini-3`, `limit_name=SearchRequestUsage`, `method=""`,
  resource `generativelanguage.googleapis.com/Location`, `location=global`.
  Three returned increments of 1 ended at `2026-10-15T20:32:22Z`,
  `20:41:22Z`, and `21:10:22Z`. Their observed sum is 3, not a guaranteed
  complete billing total.
- Same family's `/limit`: GAUGE/INT64, nine returned points all
  `9223372036854775807`; latest at `2026-10-15T21:10:00Z`. `/exceeded`
  returned no series; absence is not a proof that no errors occurred.
- `serviceruntime.googleapis.com/quota/rate/net_usage`, filtered by
  `resource.labels.service="generativelanguage.googleapis.com"`: two Search
  series with `metric.labels.quota_metric` respectively
  `generativelanguage.googleapis.com/search_grounding_request_per_project_per_day`
  and the same name ending `_per_user`. Both are DELTA/INT64 and contain
  increments 1, 1, 1 ending at `20:32:00Z`, `20:42:00Z`, `21:11:00Z`.
  These project and project/user views must not be added together.
- `serviceruntime.googleapis.com/quota/limit`: four Search series, for
  project, project/user, and their `_free_tier` counterparts. All returned
  values were `9223372036854775807`. Free-tier samples ended on October 13;
  no matching free-tier Search usage series was returned in the discovery.
- `serviceruntime.googleapis.com/quota/allocation/usage`: no Gemini series.
  All six Maps series queries also returned no series.

The newest Search usage sample was about 26 minutes old at discovery time,
so it exceeded the reader's 900-second freshness threshold. Raw historical
values are useful evidence, not a reason to bypass that threshold. The
generic runtime Search series are discovery evidence only, not additional
allowance inputs in the application reader.

#### Controlled Search measurement, 2026-10-15

At the operator's request, the Telegram service was temporarily stopped and
allowed to settle for 65 seconds. One `gemini-3.6-flash:generateContent`
request was sent through the existing adapter and persistent limiter, with
Google Search enabled, one configured model, no retry, and no fallback.
The prompt asked for separate current research on Nikkei, the Bank of Japan,
and US CPI. Monitoring baseline and subsequent raw time series were collected
using authenticated curl; individual Search descriptors were also confirmed
with `metricDescriptors.get`.

| Measurement | Result |
|---|---|
| Generation start / completion (UTC) | 21:44:51.982 / 21:45:07.779 |
| Gemini HTTP / outbound attempts | 200 / 1 |
| Response `groundingMetadata.webSearchQueries` | 3 distinct nonempty queries (BoJ, Nikkei, CPI) |
| Persistent local counter | 3/100 before, 4/100 after |
| Tokens reported by Gemini | input 502, output 630, thinking 2181, total 3313 |
| New Search DELTA sample | value 1; interval 21:44:22.001–21:45:22 UTC; model `gemini-3`, limit `SearchRequestUsage` |
| New generation DELTA sample | value 1; interval 21:44:49.001–21:45:49 UTC; model `gemini-3.6-flash` |
| First post-request read | 21:46:38.903 UTC; Search and generation increments visible |
| Confirmation | 21:48:50.368 UTC, 222.7 seconds after completion: same one Search increment, local count still 4 |

The bot was restored in `finally` and verified active. No additional generation
was sent during confirmation. This controlled result demonstrates that the
observed Search quota increment is not equal to the number of distinct query
strings in this response (1 versus 3). It does not independently establish
billed query units, the invoice, or remaining free allowance, and does not
justify subtracting this metric from a monthly query allowance.

Operator references: [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing),
[Google Search grounding](https://ai.google.dev/gemini-api/docs/google-search),
[Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits),
[Cloud Monitoring Gemini metric catalog](https://docs.cloud.google.com/monitoring/api/metrics_gcp_d_h),
[metricDescriptors.list](https://docs.cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.metricDescriptors/list),
[timeSeries.list](https://docs.cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.timeSeries/list).
Re-check current pricing, units, pool scope, eligible models, and reset boundaries
before any paid/live test; Search allowance is not a token-generation cost cap.

#### Single Gemini 2.5 access test, 2026-10-16

The operator reduced the proposed ten-request test to exactly one request.
At 18:36:09 UTC, the existing adapter and persistent limiter sent a
`gemini-2.5-flash:generateContent` request with Google Search enabled, asking
why Nikkei 225 fell over the last week. There were no retries or fallback.
HTTP 404 arrived after 0.603 s: "This model models/gemini-2.5-flash is no
longer available to new users." The error suggested `gemini-3.8-flash`, but
that model was not tested or configured.

Earlier `models.get` returned HTTP 200 and advertised `generateContent` for
2.5 Flash, Flash-Lite and Pro. Metadata access therefore does not prove
generation access. This test establishes rejection of 2.5 Flash for this key,
not rejection of every 2.5 variant. Service Usage exposed family `gemini-2.5`
Search limits of 1500/day free-tier and 5000/day paid-tier; these definitions
alone do not establish this billing-enabled project's free allowance.

The local Pacific-day counter increased from 0 to 1/100 because failed
outbound attempts count. No answer or usageMetadata was returned; token usage
is unavailable, not a measured zero. Before/after Monitoring reads for the
current Pacific day returned no Search, generation or runtime Search series,
including the read at 18:39:11 UTC, 181 s after the response. Empty series do
not prove zero billing. Private raw evidence was retained outside the repo.
The bot was restored and verified active; no production configuration changed.

The previously requested routing order was Gemini 2.5 daily pool first (Pacific
midnight reset), then Gemini 3 with an operator-defined rolling 30-day cap.
That policy was abandoned after the access tests below; the daily Search
pool has been removed. A rolling 30-day cap is not a calendar-month billing guarantee.

Follow-up tests checked the other two 2.5 variants, one Search-enabled
request per model, with the same question, adapter and limiter:

| Model | Request time UTC | HTTP / duration | Local counter |
|---|---|---|---|
| `gemini-2.5-flash-lite` | 18:48:13 | 404 / 0.568 s | 1 -> 2/100 |
| `gemini-2.5-pro` | 18:52:27 | 404 / 0.607 s | 2 -> 3/100 |

Both responses explicitly said the model was "no longer available to new
users". No retries, fallback, answer or usageMetadata occurred. Monitoring
reads about 181 seconds after each response still returned no current-day
Search, generation or runtime Search series. The bot was restored and
verified active after each test. All three tested 2.5 variants are therefore
unusable through this key's current `generateContent` access; this is not
evidence of a depleted Search quota or a universal shutdown for all users.
The operator's next requested experiment is Gemini 3 counters versus the
quota dashboard and billing SKU; no Gemini 3 request was sent in these tests.

#### Gemini 3 versus billing baseline, 2026-10-16

The operator declined billing export and reported a billing dashboard baseline
of 13 units for free Search SKU `7166-DCCD-7D46`, all dated October 15.
Exactly one `gemini-3.6-flash` request with Search was sent through the
adapter/limiter at 19:10:29 UTC on October 16, with no retries or fallback.
It returned HTTP 200 in 10.908 s and reported the same model version.

| Measurement | Observed |
|---|---|
| Local Pacific-day attempts | 3 -> 4/100 (the previous three were rejected 2.5 attempts) |
| Response Search queries | 2: `Japan Nikkei index October 2026`, `Nikkei 225 drop October 2026` |
| Grounding chunks / supports | 3 / 5 |
| Input / visible output / thinking / total tokens | 318 / 302 / 1470 / 2090 |
| Monitoring before, current Pacific day | No Search, generation or runtime Search series |
| Monitoring at 19:13:41 UTC, 181 s after completion | Search DELTA sum 1 (`gemini-3`), generation DELTA sum 1 (`gemini-3.6-flash`); runtime Search empty |

The response did not include a cumulative billing Search count or a remaining
allowance. A dashboard total of 15 (13 baseline plus two returned queries) is
a comparison hypothesis, not a measured billing result. Confirm the updated
SKU quantity with the same dashboard date range after billing ingestion.
The financial claims in the model's answer were not independently verified.
Raw evidence remains private outside the repository; the bot was restored
and verified active, with production configuration unchanged.

#### Telegram answer formatting

Gemini receives a short style instruction: concise opening, short paragraphs,
simple lists, no tables or nested headings, and a separate sources section.
This is not a hard output-token cap.

`/ask` answers and `/daily` briefing notes pass through
`services/telegram_formatting.py`; briefing notes are first laid out by the
local, deterministic `briefing/formatting.py` (see
[DAILY_BRIEF_CONTRACT.md](DAILY_BRIEF_CONTRACT.md)).
The renderer escapes arbitrary HTML, converts a conservative Markdown subset
(bold, italic, inline code, HTTP(S) links, headings, lists and fenced code),
removes separator lines and sends independently valid Telegram HTML chunks.
Chunk limits account for UTF-16 units, including emoji. Paragraph boundaries
are preferred; oversized lines split at spaces where possible. Unsupported
Markdown remains literal rather than being interpreted as arbitrary HTML.
No second LLM is used for this rendering; it does not verify or rewrite facts.
Other bot commands, including `/quota`, retain plain-text delivery.

#### Raspberry Pi over SSH: operator verification

These steps are a handoff checklist, not evidence that cloud or live access
works. Do not enable billing or Search as part of setup.

1. On the Pi, update the application and install repository requirements.
   Keep `.env` private (`chmod 600 .env`); set `GEMINI_MONITORING_PROJECT_ID`
   only to the intended project. Do not copy a service-account key into the repo.
2. Configure ADC through the operator's approved identity path (for example,
   `gcloud auth application-default login` in an appropriate interactive
   session, or securely provision workload identity). Confirm the ADC path and
   project locally without printing a token:
   `gcloud auth application-default print-access-token >/dev/null` and
   `gcloud config get-value project`.
3. Enable the Cloud Monitoring API and grant the two read permissions only if
   authorized. The API calls are `projects.metricDescriptors.list` and
   `projects.timeSeries.list`; they only read descriptors and time series.
   `/quota` must say `permission`, `unsupported`, `no_data`, or `stale`
   explicitly when applicable; none means zero remaining.
4. Restart the host Telegram service and send `/quota` in the authorized private
   chat. Compare its local Pacific-day request count/limit to database state and
   remote metric dimensions/timestamps to Cloud Monitoring. It must still say
   free Search allowance `UNKNOWN` unless a documented metric proves otherwise.
5. **Only after the operator independently accepts possible charges and privacy
   implications**, decide whether to enable Search. Use one authorized `/ask`
   with a low-risk question, then compare the local HTTP-attempt count and
   Monitoring samples. A response may trigger a variable number of Search
   operations; no upper bound is claimed. Do not do live tests in CI or agent
   runs.
6. If access is denied, repair ADC/permissions through the operator's normal
   process; do not broaden access automatically. To roll back, set
   `GEMINI_SEARCH_ROUTER_ENABLED=false` and
   `GEMINI_API_GOOGLE_SEARCH=false`, then restart the bot. Legacy behavior is
   restored with the router disabled; `/quota` remains best-effort.

## Raspberry Pi GUI launch and live verification

1. Set `GEMINI_API_KEY` in `.env` to use the default API provider. The explicit
   `gemini_browser` and `copilot` providers still require the legacy browser setup.
2. Follow [OLLAMA_SETUP.md](OLLAMA_SETUP.md), pull your chosen model and verify
   `/api/generate`.
3. In `.env`, set the Telegram token/allowed user and `GEMINI_API_KEY`, and
   `BACKEND_BASE_URL=http://127.0.0.1:8000` (or port used by your API).
4. From the repository root in the Pi user's GUI session:

   ```bash
   python -m pip install -r requirements.txt
   python telegram_bot.py
   ```

   Stop any existing Compose Telegram poller first (`docker compose stop telegram`);
   do not run two pollers with one token. The stock API image does **not** install
   Chromium, mount a profile, forward GUI sockets or expose host Ollama at container
   localhost. The supported GUI MVP launch is the **host process**, not the stock
   Compose Telegram container. Existing non-AI Compose commands remain available.
5. Send `/ask Dlaczego kurs PKO BP spadał ostatni tydzień, co mówią rynki?`
   in a private chat. Check the answer and the log files.
   Send another question to check freshness. Test Ollama being offline: raw web
   text should still arrive. Test missing browser login and unauthorized access.

The default API provider sends one request to Gemini and does not automatically
fall back to Selenium on errors or quota limits. Browser providers remain
available only through explicit provider selection. API-generated answers do not
guarantee actual web research, freshness or factual accuracy.

The synchronous poller processes one request at a time; while an `/ask` is in
progress other commands wait. Input is limited to 4,000 characters, output is
split into 3,900-character messages. Browser startup/cleanup can add latency beyond
the page/response budgets. A bounded worker queue is future work, not part of this
implementation.

## Extending engines

For an Office Copilot or Claude adapter:

1. Subclass `WebSearchEngine`; implement `ask`, timeout/error handling, cleanup,
   and request/response/error logs using `get_logger("web_search")`.
2. Where appropriate, reuse the browser adapter by overriding `engine`, `url`,
   input/response/busy/auth selectors; verify selectors and completion behavior
   for the actual service. Authentication remains manual.
3. Register the class in `WEB_SEARCH_ENGINES` in `services/llm/factory.py`.
4. Add provider configuration to `.env.example`, isolated fake-driver tests,
   and target-device verification. Set `WEB_SEARCH_ENGINE` to the registry key.

The included `copilot` adapter targets **consumer** `copilot.microsoft.com`, not
Office/Microsoft 365 Copilot. `office_copilot` and `claude` are not implemented
aliases and must not silently route to a different service.

For another local runtime, subclass `LocalLLMService` (or reuse the HTTP adapter
for an OpenAI-compatible server), register it in `LOCAL_LLM_ENGINES`, and add
`httpx.MockTransport` tests. Keep instructions separate from untrusted source
material and validate nonempty output. Do not add tool execution.

## Logging and tests

`services/logging_config.py` configures only `eclipsis.ai` loggers. Existing API
database logging is unchanged. Rotating `llm.log`, `web_search.log`, and `bot.log`
each keep three backups of up to 5 MB plus the current file, and also log to stderr.
Records include UTC timestamp, level, component, action, request ID, latency,
message, context and error/traceback details. `/ask` uses one correlation ID across
its bot, search and model records. Every ERROR is additionally written as flat JSON
to `bot_errors.log` (daily rotation, five files kept).

Requests, model/instructions, source text, responses and failure categories are
logged at INFO/ERROR; fallback at WARNING. Redaction covers sensitive keys,
credential-bearing URLs, bearer values, Telegram token URLs, secret-looking
assignments and configured environment secret values, including nested context
and tracebacks. HTTP/browser wire logging is suppressed. Free-form personal
information is **not** automatically anonymized: restrict access to logs/profiles
and never publish raw logs. Logs are ignored by Git.

```bash
python -m pytest -q tests/test_llm_services.py tests/test_telegram_bot.py tests/test_logging.py
python -m pytest -q
```

Tests isolate browser/network interactions; passing them is not evidence of a
successful live login, unchanged provider UI or a working Pi model.
