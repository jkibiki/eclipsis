# eclipsis

[![tests](https://github.com/jakubskibicki/eclipsis/actions/workflows/tests.yml/badge.svg)](https://github.com/jakubskibicki/eclipsis/actions/workflows/tests.yml)

FastAPI + SQLAlchemy + PostgreSQL backend for tracking a personal investment
portfolio.

## AI investment analyst MVP (Pi validation pending)

The `/ask` flow is **Telegram → Gemini API (API key from `.env`) → local Llama
via Ollama → Telegram**. Gemini API is the default and has no automatic
Selenium fallback; legacy browser providers remain explicitly selectable.
The local model summarizes the Gemini response.

- [MVP status and implementation plan](docs/MVP_STATUS.md) — current progress,
  dependencies, owners and acceptance criteria.
- [Coding agent workflow](docs/AGENTS.md) — read state → work → save state.
- [Architecture](docs/ARCHITECTURE.md#eksperyment-mvp-gemini-free--lokalny-llm)
  and [features](docs/FEATURES_ROADMAP.md#eksperyment-gemini-free--lokalny-llm).
- Setup: [Ollama](docs/OLLAMA_SETUP.md); see
  [LLM architecture](docs/LLM_ARCHITECTURE.md) for Gemini API configuration.
- [Full Raspberry Pi setup and component tests](SETUP_RASPBERRY_PI.md),
  [copy-paste quick start](QUICK_START.md), [pytest guide](tests/README.md)
  and [troubleshooting](docs/DEBUGGING.md).

Daily briefs, portfolio context and report storage follow after interactive
Q&A works. The existing portfolio/watchlist commands remain unchanged.

| Endpoint | Purpose |
|---|---|
| `GET /health`, `GET /db-check` | Liveness and database connectivity |
| `GET/POST /portfolio`, `GET/PUT/DELETE /portfolio/{symbol}` | Portfolio holdings |
| `GET /portfolio/fx-impact`, `/currency-exposure`, `/results` | FX impact, exposure, weekly results |
| `GET/POST /watchlist`, `GET/PATCH/DELETE /watchlist/{symbol}` | Watched instruments |
| `GET/POST /instruments`, `GET/PATCH/DELETE /instruments/{symbol}` | Instrument catalogue (`?asset_type=ETF` filter) |
| `GET/POST /transactions`, `GET/PATCH /transactions/{id}` | Transaction ledger (`?symbol=VWCE.DE&transaction_type=BUY` filters) |
| `POST /prices/refresh` | Fetch daily prices with provider fallback for portfolio/watchlist symbols, see [Prices](#prices-multi-provider) |
| `GET /instruments/{symbol}/prices` | Stored price history (newest first, `?limit=100`) with `last_updated` and the latest price in `BASE_CURRENCY` |
| `GET /logs`, `GET /logs/summary`, `GET /logs/errors` | Application logs stored in PostgreSQL (`?level=ERROR&days=7`); require the `X-API-Key` header (`LOGS_API_KEY`), see [docs/LOGGING.md](docs/LOGGING.md) |

Interactive documentation (Swagger UI): `http://127.0.0.1:8000/docs`.

## Telegram Preview (GitHub Actions)

Podgląd korzysta z **istniejącego bota** i wysyła ciche wiadomości testowe
wyłącznie do właściciela. Nie wdraża aplikacji, nie uruchamia Raspberry Pi,
pollingu bota, bazy ani LLM. Runner GitHub używa standardowego Pythona i tego
samego formatowania i podziału wiadomości co `/ask`, `/fx` lub `/exposure`,
ze stałymi, fikcyjnymi danymi. Exposure pozostaje zwykłym tekstem, FX — HTML.

### Konfiguracja sekretów

W repozytorium otwórz **Settings → Secrets and variables → Actions →
New repository secret** i dodaj oba wymagane sekrety:

| Secret | Wartość |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token istniejącego bota Telegram (ten sam co w aplikacji). |
| `TELEGRAM_ALLOWED_USER_ID` | Własny dodatni numeryczny identyfikator użytkownika Telegram, np. `123456789`. Nie nazwa `@user`, ID grupy ani kanału. |

Najpierw otwórz prywatny czat z tym botem i wyślij `/start` — bot nie może
sam rozpocząć rozmowy. Sekrety lokalnego `.env` nie są automatycznie dostępne
w Actions. **Nie commituj sekretów ani tokena**, nie wpisuj ich w YAML, treść
PR ani logi. Workflow nie wymaga osobnego bota ani `TELEGRAM_CHAT_ID`;
odbiorcą jest zawsze `TELEGRAM_ALLOWED_USER_ID`. Brak konfiguracji, niepoprawne
ID lub błąd API kończą krok czytelnym błędem bez wypisywania tokena.

### Uruchomienie i akceptacja

1. Workflow `.github/workflows/telegram-preview.yml` wraz z nowymi inputami musi najpierw znaleźć się
   na domyślnej gałęzi repozytorium: GitHub udostępnia ręczne
   `workflow_dispatch` dopiero wtedy. To jednorazowe dodanie infrastruktury;
   pierwszego preview tego PR nie da się uruchomić przyciskiem przed tym krokiem.
2. Pracując ze Studio na zaufanym feature branchu, zmień formatter
   `services/telegram_formatting.py` (ask) lub
   `services/telegram_currency_formatting.py` (fx/exposure) i wypchnij commit.
   Próbki edytuj na tym samym branchu w `tests/fixtures/preview/`:
   `{metoda}_happy.json` lub `{metoda}_missing-data.json` (ask: pliki `.txt`
   z Markdown). Zachowaj strukturę JSON; używaj wyłącznie fikcyjnych danych,
   nigdy prywatnych raportów. `missing-data` pokazuje brak cen i par FX.
3. Otwórz **Actions → Telegram Preview → Run workflow**, wybierz ten feature
   branch, `preview_kind` (`ask`, `fx`, `exposure`) i `scenario`
   (`happy`, `missing-data`), po czym uruchom. Nie ma wysyłki przy każdym pushu. Wybranie `main` lub
   tagu pomija zadanie i niczego nie wysyła.
4. Sprawdź prywatną wiadomość `🧪 PREVIEW — TEST`: zawiera branch, pierwsze
   7 znaków SHA i inicjatora uruchomienia (również przy ponownym uruchomieniu)
   oraz metodę/scenariusz i sformatowaną próbkę z fikcyjnymi danymi.
   Długie raporty są dzielone; każda wiadomość ma oznaczenie TEST.
5. Oceń wygląd w Telegramie; w razie potrzeby popraw branch i uruchom ponownie.
   **Zmiany formatowania mergujemy do `main` dopiero po akceptacji preview.**

To podgląd formatowania, nie test obliczeń ani uruchomienie bota z brancha.
Komenda `/fx` wysłana do działającego bota nadal korzysta z wdrożonej wersji.

Uruchamiaj workflow wyłącznie na sprawdzonych branchach: kod wybranego brancha
otrzymuje dostęp do tokena istniejącego bota. Nie uruchamiaj go na niezaufanym
kodzie z forków/PR. Sukces kroku oznacza potwierdzenie `ok=true` z Bot API;
ostatecznym sprawdzeniem wyglądu jest wiadomość w Telegramie.

## Business rules and tradeoffs

- Quantities and prices are `Decimal` values and are returned as JSON strings.
  Quantities: `> 0`, max 6 decimal places; prices: `>= 0`, max 2 decimal
  places. `NaN`/`Infinity` are rejected. Send values as strings
  (`"10.5"`) to avoid client-side float rounding.
- Symbols, ISINs, currencies and types are trimmed and upper-cased. Currency
  must be a 3-letter code (`EUR`, `PLN`, ...). ISIN must have the
  `CC` + 9 alphanumerics + check-digit shape (the checksum is not verified).
- Instrument `asset_type`: `ETF`, `STOCK`, `BOND`, `FUND`, `CRYPTO`,
  `COMMODITY`, `CASH`, `FOREX`, `OTHER`. Forex pairs use a slash
  (`EUR/USD`, also in URLs: `/instruments/EUR/USD`). The instrument symbol is immutable (price
  history references it); an instrument with price history cannot be deleted
  (`409`).
- Transaction `transaction_type`: `BUY`, `SELL`, `DIVIDEND`. A transaction
  must reference an existing portfolio holding (`404` otherwise) and use the
  holding's currency (`422` otherwise; omit `currency` to inherit it). No FX
  conversion is performed. `date` defaults to now (UTC); timezone-aware dates
  are converted to UTC; future dates are rejected.
- `total = quantity * price`, rounded half-up to 0.01. For `DIVIDEND`,
  `quantity` is the number of units held and `price` the dividend per unit.
- Creating a transaction updates the holding in the same database
  transaction (row locked with `SELECT ... FOR UPDATE` on PostgreSQL):
  - `BUY` increases quantity and recalculates the weighted average purchase
    price (rounded half-up to 0.01);
  - `SELL` decreases quantity, keeps the average price, and is rejected with
    `409` if it would sell more than is held (a holding may reach `0`);
  - `DIVIDEND` does not change the holding.
- The ledger is append-only: there is no `DELETE /transactions/{id}` and
  `PATCH` may only change `notes`. Correct mistakes with a compensating
  transaction (and, if needed, `PUT /portfolio/{symbol}`). A holding with
  transaction history cannot be deleted (`409`), so history is never lost
  silently.
- Known limitations: the initial quantity given in `POST /portfolio` and
  manual `PUT /portfolio/{symbol}` edits are not recorded as transactions;
  fees/taxes are not modelled; tables are created with
  `Base.metadata.create_all` (no migrations yet), which does not alter
  existing tables. New tables (e.g. `logs`) are added to an existing
  database by running `python models.py` (the API container does this on
  start).

## Configuration (.env)

Copy the template and fill in local values. `.env` is in `.gitignore`; never
commit it.

```powershell
Copy-Item .env.example .env
```

| Variable | Used by | Example |
|---|---|---|
| `DATABASE_URL` | API/scripts started on Windows | `postgresql+psycopg://postgres:<password>@localhost:5432/eclipsis` |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Docker Compose | `eclipsis`, `eclipsis`, a long random password (letters/digits) |
| `POSTGRES_HOST_PORT` | Compose host port for PostgreSQL | `5433` (default) |
| `BACKUP_DIR`, `BACKUP_MAX_BYTES`, `BACKUP_MIN_FREE_BYTES` | Local backup buffer and disk safety thresholds | `/var/tmp/eclipsis-backups`, `1073741824`, `4294967296` |
| `BACKUP_DAILY_RETENTION`, `BACKUP_WEEKLY_RETENTION`, `BACKUP_MONTHLY_RETENTION` | OneDrive retention counts | `7`, `4`, `12` |
| `RCLONE_REMOTE`, `RCLONE_CONFIG` | OneDrive destination without an rclone crypt layer, and rclone config path | `eclipsis-onedrive:EclipsisBackup`, `~/.config/rclone/rclone.conf` |
| `API_BIND_HOST` | Compose host binding for the API | `0.0.0.0` (default, includes LAN); `127.0.0.1` for localhost only |
| `API_HOST_PORT` | Compose host port for the API | `8000` (default) |
| `TELEGRAM_BOT_TOKEN` | Telegram polling bot (keep secret; see [Telegram MVP](docs/TELEGRAM_INTERFACE.md)) | BotFather token |
| `TELEGRAM_ALLOWED_USER_ID` | The single Telegram user allowed to read data and confirm watchlist changes | Numeric Telegram user ID |
| `BACKEND_BASE_URL` | Backend URL used by bot | `http://api:8000` in Compose |
| `ENVIRONMENT`, `LOG_LEVEL`, `LOG_TO_DB`, `LOG_TO_CONSOLE`, `LOG_FILE` | Logging (see [docs/LOGGING.md](docs/LOGGING.md)) | `development` (default): console, DEBUG |
| `LOGS_API_KEY` | API key for `GET /logs*` (`X-API-Key` header); empty disables those endpoints | output of `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `API_LOG_LEVEL`, `API_LOG_TO_CONSOLE` | Logging of the Compose API container (always `production`) | `INFO`, `false` |
| `TWELVE_DATA_API_KEY` | Enables Twelve Data for US instruments and forex fallback; never commit the key | key from twelvedata.com |
| `NBP_ENABLED` | Enables NBP table A mid rates as primary forex source, no key required | `true` |
| `YFINANCE_ENABLED` | Enables Yahoo Finance, no registration required | `true` |
| `STOOQ_ENABLED` | Enables Stooq, no registration required | `true` |
| `TWELVE_DATA_REQUESTS_PER_MINUTE` | Throttle for Twelve Data requests | `8` (default, free plan) |
| `BASE_CURRENCY` | Currency used to value prices | `PLN` (default) |
| `PRICE_SCHEDULER_ENABLED` | Daily automatic price refresh at 18:00 UTC | `true` (default) |
| `PRICE_STARTUP_REFRESH_ENABLED` | Background freshness check and missed-run recovery on startup | `true` (default) |

**Which database URL?**

- API on Windows (`uvicorn` in `.venv`) talking to PostgreSQL in Docker:
  host is `localhost` and the *published host port*: `5432` for the
  manually started `eclipsis-postgres`, or `5433` for the Compose database.
- API inside Compose: host is the service name `db` and port `5432`
  (`postgresql+psycopg://<user>:<password>@db:5432/<db>`). `compose.yml`
  builds this URL from the `POSTGRES_*` variables; the `DATABASE_URL` line in
  `.env` is ignored by the container. `localhost` inside a container means
  the container itself, not Windows.

## Local development (Windows, PowerShell)

```powershell
cd C:\R\eclipsis
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python scripts\test_database.py      # checks DATABASE_URL
python models.py                     # creates missing tables
python -m uvicorn main:app --reload
```

In a second terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/db-check
Start-Process http://127.0.0.1:8000/docs
```

## Tests (pytest)

Tests use an isolated in-memory SQLite database by default; they never touch
the database from `DATABASE_URL`, and PostgreSQL does not need to be running:

```powershell
python -m pytest
python -m pytest -v tests\test_transactions.py   # single file
python -m pytest --cov=main --cov=models --cov=schemas --cov=logging_config --cov=routes --cov=prices --cov-report=term-missing
```

Optionally run the same tests against a **dedicated** PostgreSQL test
database. Its name must contain `test`, because every table is dropped and
recreated for each test:

```powershell
docker exec eclipsis-postgres psql -U postgres -c "CREATE DATABASE eclipsis_test;"
$env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:<password>@localhost:5432/eclipsis_test"
python -m pytest
Remove-Item Env:TEST_DATABASE_URL
```

**GitHub Actions** (`.github/workflows/tests.yml`) runs the tests on every
push to any branch and on pull requests, on Python 3.11 and 3.12, against a
PostgreSQL service container, with a coverage report. Results appear as
checks on the commit/PR; details, the coverage summary and the
`coverage.xml`/`junit.xml` artifacts are under the **Actions** tab. Run the
tests locally before pushing.

## Prices (multi-provider)

Daily prices use geography-aware routing, with fallback on provider errors:

| Coverage / canonical symbols | Primary | Fallback | Notes |
|---|---|---|---|
| US stocks and ETFs: `AAPL`, `VOO` | Twelve Data | Yahoo Finance (`yfinance`) | Basic-plan access depends on instrument |
| Forex: `EUR/USD`, `USD/PLN` | NBP (table A mid) | Twelve Data | NBP needs no key; Twelve Data needs a configured key |
| European ETFs: `VWCE.DE`, `EUNL.DE` | Yahoo Finance | Stooq where available | Twelve Data Basic does not cover VWCE |
| Polish equities: `PKO.WA` | Stooq | Yahoo Finance | Warsaw listing, quoted in PLN |

This table describes routing, **not a promise of permanent coverage**. Actual
sample-download results and access blockages are recorded in
[`docs/live-price-results.json`](docs/live-price-results.json).

**Getting an API key:** create a free account at
<https://twelvedata.com/> (*Sign up*), then copy the key from the dashboard
(*API Keys*). Put it in `.env` (never commit it) and restart the API
(`docker compose up -d --wait` on the Pi):

```
TWELVE_DATA_API_KEY=<your key>
```

The free *Basic* plan allows 8 requests per minute and 800 per day. The app
throttles per minute; monitor total usage yourself to stay within daily credits.
Many non-US listings need a paid plan. An API key exposed in chat should be
rotated; if a key is ever committed, revoke/rotate it immediately and remove
it from Git history. Keys belong only in environment variables / uncommitted
`.env`, never source code, request URLs, logs or test artifacts.

**Symbol mapping:** use exchange-qualified tickers consistently in instruments,
portfolio and watchlist: `VWCE.DE`/`EUNL.DE` for German listings and `PKO.WA`
for Warsaw (not `PKO`, which is ambiguous and would be routed as US).
The Stooq adapter maps `PKO.WA` to Stooq's `pko`; `.DE` stays `.de`.
Use `EUR/USD` for forex. Invalid/control characters and unknown exchange
mappings are rejected, rather than guessing a different instrument.
US share-class notation such as `BRK.B`/`BRK.A` is routed as US; Yahoo's
adapter translates it to `BRK-B`/`BRK-A` while preserving the canonical symbol.
Stooq uses structured historical CSV (`/q/d/l/`), not HTML scraping or an
intraday quote. It conservatively requests bars through the previous calendar
day; a refresh after today's close may therefore still use the prior session.

**Refresh mechanism:**

- `POST /prices/refresh` fetches the latest daily close for every symbol in
  the portfolio and the watchlist, then the FX rates `CUR/BASE` needed to
  value them in `BASE_CURRENCY` (e.g. `USD/PLN`). Requests are throttled per
  provider, including Twelve Data's `TWELVE_DATA_REQUESTS_PER_MINUTE` (8 by default).
  The response lists `refreshed` prices
  and `failed` symbols with the reason (unknown symbol, missing price,
  network error). Transient failures receive bounded exponential-backoff
  retries; permission, unsupported-symbol and invalid-response errors move
  directly to fallback. Rate-limited providers enter a cooldown honoring
  `Retry-After`; other providers and symbols can continue. All attempts log
  provider, symbol and a sanitized outcome, not raw bodies or credentials.
  Provider network calls use a 10-second timeout. A second concurrent refresh
  returns `409`. With all providers disabled the endpoint returns `503`.
- A scheduled job (APScheduler, inside the API process) runs the same refresh
  **every day at 18:00 UTC**. Its summary and errors are recorded in the
  `logs` table (`user_action = prices.scheduled_refresh`, `endpoint =
  SCHEDULER daily_price_refresh`), visible via `GET /logs`. Disable it with
  `PRICE_SCHEDULER_ENABLED=false`. Startup checks for missing prices, a missed
  18:00 UTC run or stale trading dates and queues a catch-up refresh without
  blocking startup. Disable only the catch-up with
  `PRICE_STARTUP_REFRESH_ENABLED=false`. Runs coalesce, with a one-hour
  misfire grace period. Run a single API worker/instance to avoid duplicate
  schedules; rate limiting and refresh locks are process-local.
- Prices are stored in the `price_history` table (`symbol`, `price`,
  `currency`, `timestamp`, `trading_date`, `source`, `fetched_at`,
  `instrument_id`, `adjusted`) as `NUMERIC` and handled as
  `Decimal`; Yahoo's library numbers are converted through strings before
  persistence. JSON returns prices as strings. One row per symbol,
  trading day and source: refreshing again the same day updates the row.
  All times are UTC; daily quotes are stored at 00:00 UTC of the trading
  date. `instrument_id` links registered instruments; it is nullable for
  FX/portfolio symbols without an instrument entry. `adjusted=false` identifies
  Yahoo's `Close` with `auto_adjust=False` (Yahoo may still account for splits);
  `null` means the source's adjustment basis is
  unspecified (Twelve Data quotes / Stooq). Do not mix adjustment bases for
  performance analysis. Run `python models.py` (done on container start) to
  create/upgrade the table and backfill existing dates and instrument links.
- `POST /instruments` verifies the symbol through the router first (`422` if
  unknown, `503` if it cannot be checked, e.g. rate limit or network error).
  If `currency` is omitted, the provider's currency is used. `data_source`
  does not bypass verification or override geography routing. Verification
  is skipped for `CASH` or when **all** providers are explicitly disabled
  (offline instrument management).

**Last updated:** `GET /instruments/{symbol}/prices` returns `last_updated`
(when the price was last successfully retrieved, UTC), the `latest` price with
`trading_date`, `source`, `adjusted`, `instrument_id`, and `retrieved_at`
(alias of the backward-compatible `fetched_at`), the `fx_rate` to `BASE_CURRENCY` and
`latest_price_in_base_currency` (rounded half-up to 0.01; `null` when no FX
rate is stored yet). **Retrieval time is not market time:** refreshing a
Friday bar on Sunday updates `last_updated`, not its trading date. The router
rejects future dates and quotes older than seven calendar days, allowing
weekends and short market holidays. This is daily-bar freshness, not a
real-time quote guarantee; markets still open at 18:00 UTC may only have the
previous completed close. No cached/fabricated price is returned as a successful
refresh when all providers fail. Historical rows remain readable, with their
original dates; failed attempts never advance `last_updated`. Stored FX
conversions are historical too, not a guarantee of a live exchange rate.
When Twelve Data reports an open market (including weekday forex), the adapter
fetches a completed daily bar rather than using an intraday quote. Yahoo's
same-day bar is accepted only when exchange-session metadata proves the session
has ended; otherwise the previous completed close is used.

**Access and terms:** `yfinance` is unofficial and Yahoo data is intended for
personal use; review [yfinance's notice](https://github.com/ranaroussi/yfinance)
and [Yahoo's terms](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html).
Stooq is not a stock exchange or an unlimited API; review
[Stooq's terms](https://stooq.pl/t/) before use. Treat these integrations as
personal/non-commercial research, not permission to redistribute data or use
it commercially. Neither offers guaranteed permanent access; blocks, schema
changes, rate limits and unavailable listings are reported as failures.

```powershell
Invoke-RestMethod -Method POST http://127.0.0.1:8000/prices/refresh
Invoke-RestMethod http://127.0.0.1:8000/instruments/AAPL/prices
Invoke-RestMethod http://127.0.0.1:8000/instruments/USD/PLN/prices
```

## Logging

Development (default): logs to the console at DEBUG. Production
(`ENVIRONMENT=production`, used by Docker Compose): INFO and above go to the
PostgreSQL `logs` table and to the rotating file `logs/eclipsis.log`.
User actions (create/update/delete) are logged with resource IDs, errors
with full tracebacks; secrets are redacted. See
[docs/LOGGING.md](docs/LOGGING.md).

## Docker Compose (API + PostgreSQL)

`compose.yml` runs the API (built from `Dockerfile`) and `postgres:16-alpine`
with a persistent named volume (`eclipsis_postgres_data`), healthchecks, and
API startup only after the database is healthy. The API container creates
missing tables on start. PostgreSQL is published on `127.0.0.1` only.
The API is published on all host IPv4 interfaces (`API_BIND_HOST=0.0.0.0`)
by default, allowing LAN access. Set `API_BIND_HOST=127.0.0.1` in `.env`
for localhost-only access, then rerun `docker compose up -d --build --wait`.

**Security:** the API is available to clients that can reach the published
port, including routes that read or modify portfolio data. Use only on a
trusted LAN and restrict access with appropriate network/firewall rules.
Do not port-forward this API to the Internet. `LOGS_API_KEY` authenticates
only `/logs*`; it does **not** authenticate the other API routes.

**Coexistence with `eclipsis-postgres`:** Compose containers are named
`eclipsis-db-1` and `eclipsis-api-1`, so names never clash. The Compose
database is published on host port `5433` by default, so it can run next to
`eclipsis-postgres` on `5432`. The Compose database is a separate, empty
database; data in `eclipsis-postgres` is not copied. If the local
`uvicorn` already uses port `8000`, stop it (`Ctrl+C`) or set
`API_HOST_PORT=8001` in `.env`. To retire the manual container instead
(back up first if its data matters; after `docker rm` its data is only in a
detached volume, if any):

```powershell
docker exec eclipsis-postgres pg_dump -U postgres -f /tmp/eclipsis-backup.sql eclipsis
docker cp eclipsis-postgres:/tmp/eclipsis-backup.sql .\eclipsis-backup.sql
docker stop eclipsis-postgres
docker rm eclipsis-postgres
```

With `eclipsis-postgres` removed you may set `POSTGRES_HOST_PORT=5432`.

Start and verify:

```powershell
# set POSTGRES_PASSWORD in .env first
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps                     # both services "healthy"
docker compose logs --tail=50 api
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/db-check
Start-Process http://127.0.0.1:8000/docs
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dt"'
```

### Telegram polling MVP

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_ID` in `.env`, then start
the API and database with Compose:

```sh
docker compose up -d --build --wait
```

The bot supports `/start`, `/health`, `/portfolio`, `/watchlist`, `/watch SYMBOL`,
and `/unwatch SYMBOL`. Watchlist mutations require explicit inline confirmation
within five minutes. Lists include stored price source, quote/fetch times (UTC),
and an explicit daily-data freshness or missing-data status; these are not live quotes.

Manual price collection (authorized user, private chat only; no confirmation):

- `/refresh_prices`: force collection of the latest available daily prices now.
  NL equivalents: “odśwież ceny”, “wymuś refresh cen”, “odśwież ceny teraz”.
- `/refresh_prices_yesterday`: fetch/update prices for the previous calendar day
  in UTC, including required FX rates. NL equivalents: “pobierz ceny za wczoraj”,
  “uzupełnij wczorajsze ceny”, “odśwież ceny za wczoraj”.

These commands take no arguments and work through the same handlers as NL intents
`prices.refresh_now` and `prices.refresh_yesterday`. Collection can take several
minutes due to provider throttling; concurrent refreshes are rejected. Replies
report saved quotes and missing/failed symbols. A non-trading day or unavailable
historical quote is reported as missing, never replaced with a different day's price.
“Now” does not promise live/intraday quotes.

Integration modules: `telegram_bot.py`, `services/telegram_actions.py`,
`routes/prices.py` (`POST /prices/refresh`, `POST /prices/refresh-yesterday`),
and `prices/service.py`, `prices/router.py`, `prices/providers.py`.
Tests (mocked providers and isolated test database; no live Telegram calls):

```sh
python -m pytest -q tests/test_prices.py tests/test_price_providers.py tests/test_price_integration.py tests/test_telegram_bot.py tests/test_telegram_actions.py tests/test_telegram_aliases.py
```

On Raspberry Pi, the deploy workflow runs the Telegram poller as a host
`systemd --user` service so Selenium can use the desktop Chromium profile. It
does not start the legacy Compose `telegram` profile. Check it with
`systemctl --user status eclipsis-telegram.service`. Setup and test details are
in [docs/TELEGRAM_INTERFACE.md](docs/TELEGRAM_INTERFACE.md).

### Raspberry Pi / Linux: apply the LAN binding update

For automatic builds and deployment on every push to `main`, see
[Self-hosted runner on Raspberry Pi](docs/SELF_HOSTED_RUNNER.md). The guide
covers ARM64 runner registration, systemd auto-start, unattended Git access,
health checks, deployment logs, and security requirements.

After these changes are merged into `main`, run from the repository directory
on the Pi, not from `~` (otherwise Compose cannot find `compose.yml`):

```bash
cd ~/eclipsis
git switch main
git pull --ff-only origin main
# Keep the existing .env, POSTGRES_* credentials, and data.
# If API_BIND_HOST is already set to 127.0.0.1, change it to 0.0.0.0 for LAN access.
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps                     # both services should be healthy

# Verify locally on the Pi (adjust 8000 if API_HOST_PORT differs).
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/db-check
curl --fail --output /dev/null http://127.0.0.1:8000/docs

# Verify via the Pi's LAN address, also from the laptop on the same LAN.
curl --fail http://192.168.0.178:8000/health
curl --fail http://192.168.0.178:8000/db-check
curl --fail --output /dev/null http://192.168.0.178:8000/docs
```

Open `http://192.168.0.178:8000/docs` in the laptop browser. Replace the IP
if the Pi's address changes. If local checks pass but LAN checks still fail,
check the Pi's firewall and router client isolation.

No `docker compose down` is needed for this update. **Never use
`docker compose down -v` for this update**: it deletes the named volumes.
`up` recreates the API as needed while preserving both the database volume
(`eclipsis_postgres_data`) and log volume (`eclipsis_api_logs`).

### PostgreSQL backup and restore

Daily encrypted PostgreSQL backups are created on the Pi host and copied to
OneDrive through rclone. The guide covers OAuth setup, crypt key handling,
retention, cron scheduling, and a laptop restore drill:
[Database backup and restore](docs/DATABASE_BACKUP.md).

example requests:

```powershell
$h = @{ symbol = "VWCE.DE"; quantity = "10"; avg_purchase_price = "100.00"; currency = "EUR" } | ConvertTo-Json
Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8000/portfolio -Body $h -ContentType "application/json"

$i = @{ symbol = "VWCE.DE"; name = "Vanguard FTSE All-World"; asset_type = "ETF"; isin = "IE00BK5BQT80"; currency = "EUR" } | ConvertTo-Json
Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8000/instruments -Body $i -ContentType "application/json"

$t = @{ symbol = "VWCE.DE"; transaction_type = "BUY"; quantity = "5"; price = "130.00" } | ConvertTo-Json
Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8000/transactions -Body $t -ContentType "application/json"

Invoke-RestMethod http://127.0.0.1:8000/portfolio/VWCE.DE    # quantity 15, avg price 110.00
Invoke-RestMethod "http://127.0.0.1:8000/transactions?symbol=VWCE.DE"
```

Test add change

Stop:

```powershell
docker compose down        # keeps the database volume
docker compose down -v     # also DELETES the database volume and all data
```
