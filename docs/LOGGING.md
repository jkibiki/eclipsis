# Logging

Eclipsis uses the standard Python `logging` module, configured in
[`logging_config.py`](../logging_config.py). All application loggers live
under the `eclipsis` namespace (`eclipsis.routes.portfolio`,
`eclipsis.routes.instruments`, `eclipsis.routes.transactions`,
`eclipsis.request`).

## What is logged

| Level | When | Example |
|---|---|---|
| `DEBUG` | Endpoint entry/exit with symbol/ID context, request duration | `Creating portfolio holding: symbol=VWCE` |
| `INFO` | User actions that change data (create, update, delete) with resource IDs | `Portfolio holding created: id=1 symbol=VWCE` |
| `WARNING` | Rejected business operations (duplicates, overselling, history exists) | `Transaction rejected, cannot sell more than held: ...` |
| `ERROR` | Unhandled exceptions (with the full traceback) and other 5xx responses | `Unhandled error while processing GET /portfolio` |

Price-provider fallback attempts are `DEBUG`: intermediate provider misses are
expected while routing a quote. A refresh that still has no usable price remains
a `WARNING`.

NLP schema failures log field paths for diagnosis, but not rejected values or
full model responses.

Each record also carries:

- `endpoint` – `METHOD /path` of the HTTP request (query strings are never
  logged);
- `user_action` – e.g. `portfolio.create`, `instrument.delete`,
  `transaction.create`, `request.error`.

### Sensitive data

- Routes log only identifiers (IDs, symbols, transaction type, quantity,
  price); request bodies and free-text `notes` are never logged.
- As a safety net every handler redacts values that look like secrets before
  they are written anywhere, including tracebacks: values of keys such as
  `password`, `token`, `secret`, `api_key` (`key=value`, `key: value`, JSON),
  `Authorization` header values and credentials embedded in URLs become `***`.

## Development vs. production

| | Development (default) | Production |
|---|---|---|
| `ENVIRONMENT` | `development` (or unset) | `production` |
| Level | `DEBUG` | `INFO` |
| Console (stdout) | yes | no |
| PostgreSQL `logs` table | no | yes |
| Rotating file `logs/eclipsis.log` (5 MB × 5 backups) | no | yes |

The Docker Compose API container always runs with `ENVIRONMENT=production`;
its log file is stored in the `api_logs` named volume (`/app/logs`).

### Configuration

Variables are read from the environment or `.env` (see `.env.example`):

| Variable | Meaning |
|---|---|
| `ENVIRONMENT` | `development` or `production` |
| `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`; overrides the environment default |
| `LOG_TO_DB` | `true`/`false`; overrides the environment default |
| `LOG_TO_CONSOLE` | `true`/`false`; overrides the environment default |
| `LOG_FILE` | Log file path; empty disables file logging |
| `LOGS_API_KEY` | Key required in the `X-API-Key` header by the `/logs` endpoints; empty disables them |
| `API_LOG_LEVEL`, `API_LOG_TO_CONSOLE` | Same as `LOG_LEVEL` / `LOG_TO_CONSOLE`, for the Compose API container only |

Examples:

```powershell
# Local uvicorn, only warnings and errors in the terminal
$env:LOG_LEVEL = "WARNING"; python -m uvicorn main:app --reload

# Local uvicorn writing to the database like production
$env:LOG_TO_DB = "true"; python -m uvicorn main:app --reload
```

```dotenv
# .env: also show application logs in `docker compose logs api`
API_LOG_TO_CONSOLE=true
```

### PostgreSQL handler

`DatabaseLogHandler` never blocks a request: `emit` only puts the formatted
record on an in-memory queue and a background thread inserts entries in
batches using its own database session. If the queue is full (10 000
entries) new records are dropped instead of slowing the API down; the
number of dropped entries is printed to stderr. If the
database is unavailable the error is printed to stderr and the API keeps
working; the file handler still receives the records.

## The `logs` table

| Column | Type | Notes |
|---|---|---|
| `id` | integer | primary key |
| `level` | varchar(20) | indexed |
| `logger_name` | varchar(100) | |
| `message` | text | redacted |
| `exception` | text | formatted traceback, redacted |
| `user_action` | varchar(255) | e.g. `portfolio.create` |
| `endpoint` | varchar(255) | e.g. `POST /portfolio` |
| `timestamp` | timestamp (UTC, without time zone) | indexed |

There are no migrations yet: the table is created by `python models.py`
(`Base.metadata.create_all`), which the API container runs on every start.
For an existing local database run `python models.py` once; other tables are
not changed.

## Reading logs

### Persistent Gemini usage ledger

Since 2026-10-17, `gemini_usage_events` independently stores per-attempt UTC
timestamps, model/version, request ID, status/HTTP/error, latency and nullable
input, visible output, thinking, total and cached token counts. It stores
Search query counts and protective budget units, never query strings or
question/answer text. It is not subject to log-file rotation or `LOG_TO_DB`.
Budget and ledger failures block Gemini sends rather than silently dropping
accounting. Unknown outcomes retain their prior Search reservation.

Run `python -m scripts.llm_usage_report --days 30` from the project directory
to read daily UTC sums by model/source/status and the rolling Search budget.
`*_known_events` reports metadata coverage; NULL is not zero. Output and
thinking remain separate even though the compared billing charged both as
output. A historical Search baseline is labelled `billing_baseline`; it does
not represent an API call or measured historical token usage.
See [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md) for the budget heuristic,
deployment, baseline and limits of billing accuracy.

### Natural-language routing audit

Authorized private Telegram requests record their original text (after trimming,
up to 1000 characters) and the engine that decided or failed. Slash commands and
unauthorized/group messages are excluded. Secrets in queries are redacted; full
model responses and prompts are not included in the routing audit.

Events use logger `eclipsis.ai.routing`, `action=nl_routing` and
`user_action=telegram.nl_routing`. The bot writes them to `logs/routing.log`
(5 MB, 3 backups, under `LOG_DIR`) and to the existing `logs` table when
`LOG_TO_DB=true` (the production default). No new table or schema migration is
needed. The managed `deploy/94-routing-audit.conf` drop-in explicitly enables
database delivery for the host bot, which otherwise defaults to development.
The message is JSON, so routing fields survive database persistence:

- `request_id`: common to all engine attempts for one parsed query;
- `query`, `query_truncated`, `engine`, `outcome`;
- `stage`: `primary`, `fallback`, or `configuration` for model paths;
- `method` or `actions`, `confidence`, `requires_confirmation`, `missing_fields`
  for parsed decisions;
- `error_type`, `error_kind` for failures; `latency_ms` for model attempts.

Engines include `alias`, `currency_report`, `deterministic`, `ollama`,
`lm_studio`, and `gemini`. Outcomes distinguish `decided`, `clarification`,
`unmatched`, `rejected`, and `failed`. Internal local-engine fallback is also
recorded: an Ollama failure followed by LM Studio success names both engines.
Low-confidence or incomplete results do not trigger extra fallback calls.
A routing decision is not proof that the requested operation was executed;
writes still require the existing confirmation flow.

```sql
SELECT timestamp, level, message::json ->> 'request_id' AS request_id,
       message::json ->> 'query' AS query,
       message::json ->> 'engine' AS engine,
       message::json ->> 'outcome' AS outcome
FROM logs
WHERE user_action = 'telegram.nl_routing'
ORDER BY timestamp DESC, id DESC
LIMIT 100;
```

The audit contains user-supplied financial queries. Treat the database, backups
and log files as private. File rotation does not delete database rows: no new
automatic database-retention policy is introduced. Database delivery is
best-effort through the existing asynchronous queue; failures never block
routing, and the rotating file remains available.

### Gemini / Telegram request logs

The bot writes structured events to `logs/web_search.log` separately from
the API logs. Every received Gemini HTTP response records `context.http_status`,
including errors (403/429/404). Successful responses also include:

- `google_search_enabled`: whether the request enabled the Search tool; this
  alone does not prove that the model used it.
- `usage`: token counts reported by Gemini, named `input`, `output`, `total`,
  `thinking`, and `cached`. These names intentionally avoid the secret
  redactor's `token` pattern. Missing/invalid counts are omitted, not estimated
  or reported as zero. `total` may include thinking as well as input/output.
- `grounding`: counts of returned `queries`, `chunks`, and `supports`, when
  present. Raw search queries and grounding documents are not added to logs.

Token usage is per response, not an account-wide balance or billing estimate.
`daily_count` is the separate persistent local HTTP-attempt counter, including
failed requests and model fallback attempts. `/quota` reports this local cap
and read-only Cloud Monitoring availability; unknown provider limits must not
be interpreted as remaining free Search allowance.

### API

| Endpoint | Description |
|---|---|
| `GET /logs?level=ERROR&days=7&limit=100` | Newest first. `level` optional; `days` 1–365 (default 7); `limit` 1–1000 (default 100). `total` counts all matches. |
| `GET /logs/summary` | Number of entries per level in the last 24 hours |
| `GET /logs/errors?days=7&limit=50` | Recent `ERROR`/`CRITICAL` entries with tracebacks |

```powershell
$headers = @{ "X-API-Key" = "<LOGS_API_KEY from .env>" }
Invoke-RestMethod "http://127.0.0.1:8000/logs?level=WARNING&days=1" -Headers $headers
Invoke-RestMethod http://127.0.0.1:8000/logs/summary -Headers $headers
(Invoke-RestMethod http://127.0.0.1:8000/logs/errors -Headers $headers).items | Select-Object timestamp, endpoint, message, exception
```

#### API key

Logs may contain tracebacks and internal details, so the `/logs` endpoints
require the `X-API-Key` header to match `LOGS_API_KEY` (compared in constant
time). Other endpoints are not affected.

| Situation | Response |
|---|---|
| `LOGS_API_KEY` not set or empty | `503` – log endpoints disabled |
| Header missing or wrong | `401` (the attempt is logged as `WARNING`, `user_action=logs.auth`, without the key) |
| Header correct | `200` |

Set the key in `.env` (used both by a local `uvicorn` and by Compose) and
restart the API (`docker compose up -d` recreates the container):

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste as LOGS_API_KEY=... in .env
```

In Swagger UI (`/docs`) click **Authorize** and paste the key.

The key is sent in plain text over HTTP. Inside a trusted home network this
is acceptable; if the API is ever exposed beyond it, put it behind HTTPS
(reverse proxy) and/or a VPN. Compose publishes the API only on
`127.0.0.1` by default.

### SQL

```powershell
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT timestamp, level, endpoint, message FROM logs ORDER BY timestamp DESC LIMIT 20;"'
```

```sql
-- errors with tracebacks from the last 7 days
SELECT timestamp, endpoint, message, exception
FROM logs
WHERE level IN ('ERROR', 'CRITICAL') AND timestamp >= now() AT TIME ZONE 'utc' - interval '7 days'
ORDER BY timestamp DESC;

-- clean up old entries
DELETE FROM logs WHERE timestamp < now() AT TIME ZONE 'utc' - interval '90 days';
```

### Log file

```powershell
docker compose exec api tail -n 50 logs/eclipsis.log
```

## Tests and GitHub Actions

`tests/test_logging.py` covers redaction, configuration, the PostgreSQL
handler (written to the test database), route logging and the `/logs`
endpoints. Tests always use development logging and never write to the real
database or to `logs/`.

`.github/workflows/tests.yml` runs on every push (any branch) and on pull
requests:

1. starts a `postgres:16-alpine` service container and waits for its
   healthcheck;
2. installs `requirements-dev.txt` on Python 3.11 and 3.12;
3. runs `pytest` with coverage against the service database
   (`TEST_DATABASE_URL`/`DATABASE_URL` point to `localhost:5432/eclipsis_test`).

Viewing results: the status of each Python version is shown as a check on
the commit and on the pull request (a failing check blocks a green PR). Open
**Actions → tests → run** to see the log, the coverage table in the run
summary and the `test-results-python-3.x` artifacts (`coverage.xml`,
`junit.xml`).

Locally:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest --cov=main --cov=models --cov=schemas --cov=logging_config --cov=routes --cov-report=term-missing
```
