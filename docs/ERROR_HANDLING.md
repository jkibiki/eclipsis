# Error handling and Telegram notifications

`/ask` never hangs silently: every service call (web search, local LLM, Telegram
reply) is wrapped, each failure is logged to `bot_errors.log` and the user gets an
immediate Telegram message with component, error type, cause, UTC time and a retry
hint. Code: `services/error_handling.py`, `_ask_question()` in `telegram_bot.py`,
typed exceptions in `services/llm/base.py`.

```text
/ask QUESTION
  → web search (retry on timeout/connection, exponential backoff)
      ✗ → error card in Telegram + bot_errors.log, answer stops here
  → local LLM formatting
      ✗ → warning card in Telegram + bot_errors.log, raw web answer is still sent
  → answer in Telegram
```

## Error types

Adapters raise `ServiceError` subclasses that also inherit the matching builtin,
so `except TimeoutError` / `except ConnectionError` work too. Each error carries
`kind`, `component` (e.g. `GeminiWebSearchEngine`, `OllamaLLMService`) and a
short `cause`.

| Error (`error_type`) | Class / kind | Typical cause | Telegram headline |
|---|---|---|---|
| `TimeoutError` | `ServiceTimeoutError` / `timeout` | Gemini popup, slow page, Ollama slower than `OLLAMA_TIMEOUT` | ⏱️ Przekroczono czas odpowiedzi usługi. Możliwy popup w Gemini albo wolna Ollama. |
| `AuthenticationError` | `AuthenticationError` / `auth` | Google login page in the browser profile (cookies expired), HTTP 401/403 | 🔐 Logowanie nieudane. Sprawdź login do Gemini na Pi — wygasłe cookies? |
| `ConnectionError` | `ServiceConnectionError` / `connection` | Ollama not running, Chromium/chromedriver missing or crashed, no network | 📡 Utracono połączenie. Czy Ollama/Chromium działa na Pi? |
| `OutOfMemoryError` | `OutOfMemoryError` / `oom` | Ollama cannot load the model (RAM) | 💾 Brak pamięci na Pi. Zamknij inne aplikacje, zrestartuj Ollamę. |
| `ValueError` | `InvalidInputError` / `input` | Empty or rejected question | ⚠️ Nieprawidłowe dane wejściowe. Za długie pytanie? Spróbuj krótszego. |
| `RateLimitExceededError` | `ServiceError` / `quota` | Gemini API rate limit or quota exhausted; not retried automatically | ⏳ Przekroczono limit Gemini API. Spróbuj ponownie później. |
| `DailyLimitExceededError` | `ServiceError` / `daily_limit` | Local `GEMINI_API_DAILY_LIMIT` reached; the question is not sent to Google, not retried | 🛑 Osiągnięto dzienny limit zapytań do Gemini — pytanie nie zostało wysłane. |
| `SearchAllowanceUnavailable` | `ServiceError` / `quota` | Strict tier router cannot verify a fresh free Search allowance | 🛑 Darmowy limit wyszukiwania jest nieznany — pytanie nie zostało wysłane; sprawdź `/quota`. |
| class name | `ServiceError` / `configuration`, `model` | Unknown engine, missing `GEMINI_API_KEY`, bad URL, model not pulled (`ollama pull …`) | ⚙️ Błąd konfiguracji usługi. Sprawdź silnik, model i adresy w .env. |
| class name | `ServiceError` / `http`, `response` | Unexpected HTTP status, invalid/empty model output | ❗ Usługa zwróciła błąd lub nieprawidłową odpowiedź. |
| class name | any other `Exception` | Bug or unforeseen failure | 🚨 Nieoczekiwany błąd. Sprawdź /status lub zapytaj admina. |

Example Telegram message:

```text
⏱️ Przekroczono czas odpowiedzi usługi. Możliwy popup w Gemini albo wolna Ollama.

🔧 Komponent: GeminiWebSearchEngine
❌ Typ błędu: TimeoutError
💡 Przyczyna: Wykryto popup/okno dialogowe (1) blokujące stronę
📝 Szczegóły: Browser search timed out after 30s (stage: answer)
⏰ 2026-10-12 14:23:45 UTC

🔁 Ponów: /ask Dlaczego kurs PKO BP spadał?
ℹ️ Pełny ślad błędu: logs/bot_errors.log
```

Details are redacted and truncated to 100 characters; the full traceback is only
in the log.

## Retry, admin alerts, health checks, `/status`

| Setting | Default | Meaning |
|---|---|---|
| `RETRY_MAX_ATTEMPTS` | `2` | Total web-search attempts for transient errors (timeout, connection). `1` disables retries. |
| `RETRY_BACKOFF_SECONDS` | `5` | Delay before the 2nd attempt; doubles for each further attempt (5 s, 10 s, …). |
| `ERROR_ALERT_THRESHOLD` | `3` | More than this many errors within one hour sends an admin alert to `TELEGRAM_ALLOWED_USER_ID` (max once per hour). |
| `HEALTH_CHECK_INTERVAL` | `300` | Seconds between health checks in the polling loop; `0` disables. |
| `LOCAL_LLM_PREFLIGHT` | `true` | Ping `/api/tags` (Ollama) or `/v1/models` (LM Studio) with a ≤5 s timeout before each formatting request, so a stopped server fails fast. |

- Each retry sends a short `🔄 … ponawiam próbę 2/2 za 5 s.` notice. Auth, OOM,
  input and configuration errors are not retried. Worst case with defaults:
  `GEMINI_TIMEOUT` + 5 s + `GEMINI_TIMEOUT`.
- Local LLM failures are not retried: the raw web answer is sent instead, after
  a `⚠️ Formatowanie lokalnym LLM nie powiodło się` card.
- Health check: Ollama/LM Studio HTTP ping and presence of the Chromium binary
  and chromedriver. Results are logged (failures at ERROR, so they reach
  `bot_errors.log`) and shown by `/status`. It runs at startup and then between
  long polls.
- `/status`: errors in the last hour, alert threshold, last five errors and the
  last health check. Counters are in memory and reset on bot restart.

Invalid values for these settings stop the bot at startup with
`Telegram configuration error: …`.

## Logs

All files live in `LOG_DIR` (default `./logs`, ignored by Git):

| File | Contents | Rotation |
|---|---|---|
| `bot_errors.log` | Every ERROR from bot, web search, LLM and health checks, flat JSON | Daily at UTC midnight, 5 old files kept |
| `bot.log`, `web_search.log`, `llm.log` | All component records (INFO+), JSON or text | 5 MB, 3 backups |

`bot_errors.log` record (one JSON object per line):

```json
{
  "timestamp": "2026-10-12T14:23:45.123Z",
  "level": "ERROR",
  "component": "GeminiWebSearchEngine",
  "request_id": "4f0c…",
  "user_id": 12345,
  "question": "Why did PKO.BP fall?",
  "error_type": "TimeoutError",
  "error_message": "Browser search timed out after 30s (stage: answer)",
  "cause": "Wykryto popup/okno dialogowe (1) blokujące stronę",
  "message": "web_search failed: TimeoutError",
  "context": {"stage": "web_search", "error_kind": "timeout"},
  "traceback": "Traceback (most recent call last): …",
  "action_taken": "sent_telegram_notification"
}
```

The adapter that failed also writes its own ERROR record (with browser
`diagnostics` or model details in `context`), so one failed `/ask` usually gives
two lines sharing the same `request_id`.

Reading the logs:

```bash
tail -f logs/bot_errors.log | jq .
jq -r '[.timestamp, .component, .error_type, .cause] | @tsv' logs/bot_errors.log
grep '"request_id": "4f0c' logs/*.log      # one /ask across all components
```

Values are redacted like other AI logs, but questions and answers are stored
verbatim: keep logs private.

## Debugging common errors

- **Timeout, cause mentions a popup** — open Chromium with the bot profile
  (`GEMINI_PROFILE_DIR`) on the Pi GUI, close the consent/upgrade dialog, retry.
  `context.diagnostics` shows `stage` (`page_load`, `editor`, `answer`), visible
  `popups`, `editor_visible` and response count at the moment of timeout.
- **Gemini API quota error** — wait for the quota window to reset; this error is
  not retried and never switches to Selenium. A 429 does not prove that a free
  Search allowance was exhausted; `/quota` reports available read-only telemetry.
  For Ollama, raise `OLLAMA_TIMEOUT` or use a smaller model.
- **AuthenticationError** — log in to Gemini again in the dedicated profile; the
  cookies expired.
- **ConnectionError from `OllamaLLMService`** — `systemctl status ollama`,
  `curl http://localhost:11434/api/tags`.
- **ConnectionError from `GeminiWebSearchEngine`** — check `chromium --version`,
  `chromedriver --version` (versions must match), `CHROMIUM_BINARY`,
  `CHROMEDRIVER_PATH`, network access.
- **OutOfMemoryError** — `free -h`; close other apps, `sudo systemctl restart
  ollama`, or switch to a smaller/quantized model.
- **Model not available (`kind: model`)** — `ollama list`, then
  `ollama pull <OLLAMA_MODEL>` or fix `OLLAMA_MODEL`.
- **Repeated admin alerts** — look at `/status`, then `bot_errors.log`; the most
  frequent `component` + `error_type` points to the failing service.
