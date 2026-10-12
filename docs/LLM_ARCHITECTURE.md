# Pluggable LLM and web search MVP

```text
authorized private Telegram /ask QUESTION
  → web_search_factory() → Gemini Selenium/Chromium (or consumer Copilot)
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
| `WEB_SEARCH_ENGINE` | `gemini` or `copilot`; default `gemini` |
| `WEB_SEARCH_FALLBACK` | Optional second provider; empty by default |
| `GEMINI_HEADLESS`, `COPILOT_HEADLESS` | `true` by default in code; example uses `false` for GUI |
| `GEMINI_TIMEOUT`, `COPILOT_TIMEOUT` | Page-load timeout and response-wait budget, seconds; default 90 for Gemini and 30 for Copilot |
| `GEMINI_PROFILE_DIR`, `COPILOT_PROFILE_DIR` | Dedicated, authenticated Chromium user-data directory |
| `CHROMIUM_BINARY`, `CHROMEDRIVER_PATH` | Optional absolute binary paths; otherwise detected on PATH |
| `LOCAL_LLM_ENGINE` | `ollama` (default), `lm_studio`, or `none` |
| `LOCAL_LLM_FALLBACK` | Optional alternative local adapter |
| `OLLAMA_HOST`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT` | `http://localhost:11434`, `llama3.1:8b`, 60 seconds |
| `LM_STUDIO_HOST`, `LM_STUDIO_MODEL`, `LM_STUDIO_TIMEOUT` | `http://localhost:1234`, `local-model`, 60 seconds |
| `LOG_LEVEL`, `LOG_FORMAT`, `LOG_DIR` | INFO, json (or text), ./logs |

Model selection is independent of the adapter: to use Mistral in Ollama, pull
the model and set `OLLAMA_MODEL=mistral:7b`. Set the LM Studio model ID to one
served by its OpenAI-compatible local server. Keep local endpoints private.
The default Llama model is 8B; `llama2:7b-chat-q4_K_M` is a configurable 7B
alternative, not Llama 8B. Pi speed and memory requirements must be measured.

Search failures return a safe unavailability message, not fabricated results.
Cross-provider web fallback is **opt-in** because it sends the question to another
provider. No adapter blindly retries an already submitted question. Local
failures try the configured local fallback, then return the original web answer,
with warnings in `llm.log`. Unsupported names follow the same fallback rules.

## Raspberry Pi GUI launch and live verification

1. Follow [SELENIUM_SETUP.md](SELENIUM_SETUP.md) to install matched Chromium and
   ChromeDriver and manually log into a dedicated profile. Check provider terms;
   do not bypass login, CAPTCHA, access controls or rate limits.
2. Follow [OLLAMA_SETUP.md](OLLAMA_SETUP.md), pull your chosen model and verify
   `/api/generate`.
3. In `.env`, set the Telegram token/allowed user, `GEMINI_HEADLESS=false`,
   `GEMINI_PROFILE_DIR` to the authenticated **absolute** profile path, and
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
   in a private chat. Check the answer, source links/dates, and all three log files.
   Send another question to check freshness. Test Ollama being offline: raw web
   text should still arrive. Test missing browser login and unauthorized access.

Each request opens a browser, navigates to a fresh conversation, submits the
question, waits for a **new** answer with no visible stop-generation control and
stable text, collects text/link URLs and always closes the driver. No fixed
10-second sleep is used. Browser selectors and completion heuristics can change;
Gemini/Copilot must be live-verified on the target Pi. Browser answers do not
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
