# eclipsis

[![tests](https://github.com/jakubskibicki/eclipsis/actions/workflows/tests.yml/badge.svg)](https://github.com/jakubskibicki/eclipsis/actions/workflows/tests.yml)

FastAPI + SQLAlchemy + PostgreSQL backend for tracking a personal investment
portfolio.

| Endpoint | Purpose |
|---|---|
| `GET /health`, `GET /db-check` | Liveness and database connectivity |
| `GET/POST /portfolio`, `GET/PUT/DELETE /portfolio/{symbol}` | Portfolio holdings |
| `GET/POST /instruments`, `GET/PATCH/DELETE /instruments/{symbol}` | Instrument catalogue (`?asset_type=ETF` filter) |
| `GET/POST /transactions`, `GET/PATCH /transactions/{id}` | Transaction ledger (`?symbol=VWCE&transaction_type=BUY` filters) |
| `GET /logs`, `GET /logs/summary`, `GET /logs/errors` | Application logs stored in PostgreSQL (`?level=ERROR&days=7`); require the `X-API-Key` header (`LOGS_API_KEY`), see [docs/LOGGING.md](docs/LOGGING.md) |

Interactive documentation (Swagger UI): `http://127.0.0.1:8000/docs`.

## Business rules and tradeoffs

- Quantities and prices are `Decimal` values and are returned as JSON strings.
  Quantities: `> 0`, max 6 decimal places; prices: `>= 0`, max 2 decimal
  places. `NaN`/`Infinity` are rejected. Send values as strings
  (`"10.5"`) to avoid client-side float rounding.
- Symbols, ISINs, currencies and types are trimmed and upper-cased. Currency
  must be a 3-letter code (`EUR`, `PLN`, ...). ISIN must have the
  `CC` + 9 alphanumerics + check-digit shape (the checksum is not verified).
- Instrument `asset_type`: `ETF`, `STOCK`, `BOND`, `FUND`, `CRYPTO`,
  `COMMODITY`, `CASH`, `OTHER`. The instrument symbol is immutable (price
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
| `API_BIND_HOST` | Compose host binding for the API | `0.0.0.0` (default, includes LAN); `127.0.0.1` for localhost only |
| `API_HOST_PORT` | Compose host port for the API | `8000` (default) |
| `ENVIRONMENT`, `LOG_LEVEL`, `LOG_TO_DB`, `LOG_TO_CONSOLE`, `LOG_FILE` | Logging (see [docs/LOGGING.md](docs/LOGGING.md)) | `development` (default): console, DEBUG |
| `LOGS_API_KEY` | API key for `GET /logs*` (`X-API-Key` header); empty disables those endpoints | output of `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `API_LOG_LEVEL`, `API_LOG_TO_CONSOLE` | Logging of the Compose API container (always `production`) | `INFO`, `false` |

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
python -m pytest --cov=main --cov=models --cov=schemas --cov=logging_config --cov=routes --cov-report=term-missing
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

Example requests:

```powershell
$h = @{ symbol = "VWCE"; quantity = "10"; avg_purchase_price = "100.00"; currency = "EUR" } | ConvertTo-Json
Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8000/portfolio -Body $h -ContentType "application/json"

$i = @{ symbol = "VWCE"; name = "Vanguard FTSE All-World"; asset_type = "ETF"; isin = "IE00BK5BQT80"; currency = "EUR" } | ConvertTo-Json
Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8000/instruments -Body $i -ContentType "application/json"

$t = @{ symbol = "VWCE"; transaction_type = "BUY"; quantity = "5"; price = "130.00" } | ConvertTo-Json
Invoke-RestMethod -Method POST -Uri http://127.0.0.1:8000/transactions -Body $t -ContentType "application/json"

Invoke-RestMethod http://127.0.0.1:8000/portfolio/VWCE    # quantity 15, avg price 110.00
Invoke-RestMethod "http://127.0.0.1:8000/transactions?symbol=VWCE"
```

Test add change

Stop:

```powershell
docker compose down        # keeps the database volume
docker compose down -v     # also DELETES the database volume and all data
```
