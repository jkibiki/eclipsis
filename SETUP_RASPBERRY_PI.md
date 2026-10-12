# Eclipsis MVP — setup i testy na Raspberry Pi

Ścieżka: **Telegram `/ask` → Gemini w Chromium → Ollama → Telegram**.
Bot i Chromium działają na hoście Pi, jako zwykły użytkownik, nie w Dockerze.
Komendy zakładają świeży Raspberry Pi OS **64-bit z pulpitem**, Python 3.11+
i checkout w `$HOME/eclipsis`. Uruchamiaj bloki kolejno w terminalu pulpitu Pi.
Przez SSH można instalować pakiety, ale logowanie do Gemini wymaga pulpitu.

Potrzebujesz konta Google z dostępem do Gemini, bota od Telegram
[@BotFather](https://t.me/BotFather) i swojego numerycznego ID od
[@userinfobot](https://t.me/userinfobot). Logowanie i podanie sekretów są
jedynymi ręcznymi krokami. Nie publikuj `.env`, cookies ani prywatnych logów.
Automatyzację stosuj tylko zgodnie z warunkami dostawcy; nie obchodź CAPTCHA.

[Quick start](QUICK_START.md) · [Testy](tests/README.md) ·
[Debugowanie](docs/DEBUGGING.md)

## Prerequisites — sprawdź system

```bash
uname -a
uname -m
getconf LONG_BIT
python3 --version
free -h
df -h "$HOME"
printf 'DISPLAY=%s\nWAYLAND_DISPLAY=%s\n' "$DISPLAY" "$WAYLAND_DISPLAY"
```

Oczekiwane: `aarch64`, `64`, Python 3.11 lub nowszy i aktywna sesja pulpitu.
Python 3.8 ze starszych przykładów nie obsługuje składni obecnego projektu.
Llama 8B i Chromium potrzebują znacznej ilości RAM; Pi 5 z 8 GB to punkt
startowy, **nie gwarancja**, że model zmieści się z dowolnym kontekstem.
Zarezerwuj co najmniej 10 GB wolnego dysku na model, pakiety i środowisko;
więcej przy kolejnych modelach. Pobieranie i generacja mogą trwać wiele minut.

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates python3 python3-venv python3-pip nano less lsof tmux
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Wymagany Python 3.11+"'
```

Jeżeli architektura lub Python nie pasują, użyj aktualnego Raspberry Pi OS
64-bit; nie nadpisuj systemowego Pythona ani nie używaj `sudo pip`.

## Step 1: Ollama + Llama 8B

Oficjalny instalator (najpierw obejrzyj plik; `q` wychodzi z `less`):

```bash
curl -fsSL https://ollama.com/install.sh -o /tmp/ollama-install.sh
less /tmp/ollama-install.sh
sh /tmp/ollama-install.sh
sudo systemctl enable --now ollama
ollama --version
systemctl status ollama --no-pager
```

Jeżeli instalujesz bez jednostki systemd, **zamiast** `systemctl` uruchom
poniższe polecenie i pozostaw ten terminal otwarty. Nie uruchamiaj dwóch
serwerów na tym samym porcie:

```bash
ollama serve
```

W drugim terminalu (lub po uruchomieniu usługi systemd), po zapoznaniu się
z [licencją modelu](https://ollama.com/library/llama3.1):

```bash
ollama pull llama3.1:8b
ollama list
curl --fail --show-error http://localhost:11434/api/tags
```

Używamy `llama3.1:8b`, zgodnie z domyślną konfiguracją projektu.
`llama2:7b-chat-q4_K_M` to **Llama 2 7B, nie Llama 8B**. Jeżeli świadomie
wybierzesz ten wariant, pobierz go i ustaw identyczny tag w `.env`:

```bash
ollama pull llama2:7b-chat-q4_K_M
```

Nie wystawiaj niechronionego Ollama na `0.0.0.0` ani do Internetu.

## Step 2: Chromium + Selenium

Na aktualnym Raspberry Pi OS zainstaluj przeglądarkę i zgodny driver
z tego samego repozytorium systemowego:

```bash
sudo apt-get update
sudo apt-get install -y chromium chromium-driver
command -v chromium
command -v chromedriver
chromium --version
chromedriver --version
```

Główne wersje Chromium i ChromeDriver muszą być zgodne. Nazwa
`chromium-browser` ze starszych instrukcji zależy od dystrybucji.
Nie pobieraj drivera x86 na ARM. Selenium jest już w `requirements.txt`;
`webdriver-manager` nie jest potrzebny, bo używamy systemowego drivera.

## Step 3: Eclipsis Setup

Świeża instalacja:

```bash
cd "$HOME"
git clone https://github.com/jakubskibicki/eclipsis.git
cd "$HOME/eclipsis"
python3 -m venv .venv
source .venv/bin/activate
python --version
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
python -m pip show selenium
```

Jeśli masz już checkout, nie klonuj ponownie. W każdym nowym terminalu:

```bash
cd "$HOME/eclipsis"
source .venv/bin/activate
```

## Step 4: Configuration (.env) i login Gemini

Utwórz konfigurację bez nadpisywania istniejącej:

```bash
cd "$HOME/eclipsis"
test -f .env || cp .env.example .env
chmod 600 .env
mkdir -p "$HOME/.local/share/eclipsis-gemini"
chmod 700 "$HOME/.local/share/eclipsis-gemini"
printf 'GEMINI_PROFILE_DIR=%s\n' "$HOME/.local/share/eclipsis-gemini"
nano .env
```

W edytorze ustaw poniższe klucze. Token pochodzi od BotFather, ID od
userinfobot, a ścieżkę profilu skopiuj z wyniku `printf` powyżej
(w `.env` nie używaj dosłownego `$HOME` ani `~`).
Zapisz: **Ctrl+O, Enter**, wyjdź: **Ctrl+X**.

```env
TELEGRAM_BOT_TOKEN=your_token_here
TELEGRAM_ALLOWED_USER_ID=your_numeric_user_id_here
WEB_SEARCH_ENGINE=gemini
GEMINI_HEADLESS=false
GEMINI_TIMEOUT=90
LOCAL_LLM_ENGINE=ollama
OLLAMA_HOST=http://localhost:11434
OLLAMA_MODEL=llama3.1:8b
OLLAMA_TIMEOUT=300
LOG_LEVEL=INFO
LOG_FORMAT=json
LOG_DIR=./logs
ERROR_ALERT_THRESHOLD=3
RETRY_MAX_ATTEMPTS=2
RETRY_BACKOFF_SECONDS=5
```

`OLLAMA_TIMEOUT=300` jest początkowym limitem dla wolniejszego Pi, nie
obietnicą wydajności. Domyślne 60 s może nie wystarczyć przy zimnym modelu.
Używaj **`TELEGRAM_ALLOWED_USER_ID`**, nie nieobsługiwanego `TELEGRAM_USER_ID`.
Obsługiwane silniki web: `gemini`, `copilot` (konsumencki Microsoft Copilot,
nie Office/Microsoft 365 Copilot). Lokalne: `ollama`, `lm_studio`, `none`.
Alternatywy opisuje [LLM_ARCHITECTURE.md](docs/LLM_ARCHITECTURE.md).

W terminalu pulpitu otwórz dedykowany profil:

```bash
chromium --user-data-dir="$HOME/.local/share/eclipsis-gemini" \
  https://gemini.google.com/app
```

Zaloguj się ręcznie, zaakceptuj dozwolone okna zgody, zadaj próbne pytanie.
**Zamknij całe okno tego profilu przed testami Selenium i startem bota.**
Profil przechowuje sesję konta: nie zapisuj go w repozytorium ani nie
udostępniaj cookies. Nie uruchamiaj Chromium jako root lub z `--no-sandbox`.

## Step 5: Testing

Wszystkie poniższe polecenia Python wykonuj z `$HOME/eclipsis` w `.venv`.

### Test Chromium + Selenium (bez konta i sieci)

```bash
python - <<'PY'
import shutil
from selenium import webdriver
from selenium.webdriver.chrome.service import Service

options = webdriver.ChromeOptions()
options.binary_location = shutil.which("chromium") or shutil.which("chromium-browser")
driver = webdriver.Chrome(service=Service(shutil.which("chromedriver")), options=options)
try:
    driver.get("data:text/html,<title>Eclipsis test</title><p>OK</p>")
    assert driver.title == "Eclipsis test"
    print("Chromium + Selenium: OK")
finally:
    driver.quit()
PY
```

Sukces: otwiera się okno, terminal wypisuje `Chromium + Selenium: OK`.

### Test Ollama Service

Test HTTP używa **modelu i hosta z `.env`**, także gdy zmienisz model:

```bash
python - <<'PY'
import json
import os
import subprocess
from dotenv import load_dotenv

load_dotenv(".env")
host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
model = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
subprocess.run([
    "curl", "--fail", "--show-error", "--max-time", "300",
    "-X", "POST", f"{host}/api/generate",
    "-H", "Content-Type: application/json",
    "-d", json.dumps({"model": model, "prompt": "Cześć", "stream": False}),
], check=True)
PY
```

Sukces: JSON z niepustym `response` i `done: true`. Test właściwego adaptera:

```bash
python - <<'PY'
from dotenv import load_dotenv
from services.llm import OllamaLLMService

load_dotenv(".env")
print(OllamaLLMService().format_response(
    "Dywersyfikacja ogranicza koncentrację ryzyka.",
    "Podsumuj po polsku w jednym zdaniu, bez dodawania faktów.",
))
PY
```

### Test Gemini Service

To **test na żywo**, wysyłający pytanie do konta Gemini:

```bash
python - <<'PY'
from dotenv import load_dotenv
from services.llm import GeminiWebSearchEngine
from services.logging_config import setup_logging

load_dotenv(".env")
setup_logging()
print(GeminiWebSearchEngine().ask("Wyjaśnij po polsku, czym jest dywersyfikacja."))
PY
```

Sukces: niepusta nowa odpowiedź i zamknięcie przeglądarki. Login, popup,
limit konta lub zmieniony DOM mogą wymagać ręcznej interwencji.
Nie ma pliku `tests/test_gemini_service.py`; testy adapterów są wspólne:

```bash
pytest tests/test_llm_services.py -v
```

### Test Telegram Bot

```bash
python telegram_bot.py
```

Pozostaw proces uruchomiony. W **prywatnym czacie** ze swoim botem wyślij:

```text
/start
/ask Wyjaśnij dywersyfikację w trzech zdaniach.
```

Oczekiwane: potwierdzenie pracy, odpowiedź Gemini sformatowana przez Ollama
albo jawny komunikat błędu. Przy awarii lokalnego LLM może wrócić surowy
tekst web z informacją o fallbacku; nie traktuj tego jako sukcesu Ollama.
Zatrzymanie procesu: **Ctrl+C**. Tylko jeden proces pollingu na token!

### Test Full Integration

Automatyczny test przepływu `/ask` z atrapami usług:

```bash
pytest tests/test_telegram_bot.py::test_ask_runs_gemini_then_ollama_end_to_end -v
pytest tests/test_error_handling.py -v
pytest tests/ -v
```

Następnie na żywo uruchom bota jak wyżej i wyślij dwa różne `/ask`.
Sprawdź, że druga odpowiedź nie powtarza poprzedniej, a daty i źródła
nie zostały dopisane przez lokalne formatowanie. Sprawdź logi:

```bash
tail -n 50 logs/bot.log
tail -n 50 logs/web_search.log
tail -n 50 logs/llm.log
tail -n 50 logs/bot_errors.log
```

`/ask` nie wymaga API portfela/PostgreSQL. `/health`, `/portfolio`,
`/watchlist` wymagają backendu. Jeśli masz Docker Engine z Compose
([instalacja](https://docs.docker.com/engine/install/debian/)), ustaw w
`.env` losowe `POSTGRES_PASSWORD` i `API_BIND_HOST=127.0.0.1`, potem:

```bash
docker --version
docker compose version
docker compose up -d --build --wait db api
curl --fail --show-error http://127.0.0.1:8000/health
curl --fail --show-error http://127.0.0.1:8000/db-check
```

Bot na hoście domyślnie używa `http://127.0.0.1:8000`; nie wpisuj
`http://api:8000` poza Compose. Nie włączaj profilu Compose `telegram`
równocześnie z botem na hoście.

## Step 6: Run Bot Continuously

Wybierz **jedną** metodę. Najpierw zatrzymaj ręczny proces (**Ctrl+C**).

### systemd — usługa użytkownika, bez root

Ta wersja działa bez pulpitu, także po restarcie. W `.env` zmień
`GEMINI_HEADLESS=true`, pozostaw uwierzytelniony profil i przetestuj
ponownie polecenie z sekcji **Test Gemini Service**. Jeśli dostawca
nie działa w headless, użyj wariantu tmux w sesji pulpitu poniżej.

```bash
cd "$HOME/eclipsis"
nano .env
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/eclipsis-bot.service" <<EOF
[Unit]
Description=Eclipsis Telegram bot

[Service]
Type=simple
WorkingDirectory=$HOME/eclipsis
ExecStart=$HOME/eclipsis/.venv/bin/python $HOME/eclipsis/telegram_bot.py
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10
UMask=0077

[Install]
WantedBy=default.target
EOF
sudo loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now eclipsis-bot.service
systemctl --user status eclipsis-bot.service --no-pager
journalctl --user -u eclipsis-bot.service -n 50 --no-pager
```

Bot sam wczytuje `.env` z `WorkingDirectory`; nie trzeba `source .env`.
Ollama powinno mieć włączone `sudo systemctl enable --now ollama`.
Diagnostyka i zarządzanie:

```bash
journalctl --user -u eclipsis-bot.service -f
```

```bash
systemctl --user restart eclipsis-bot.service
```

```bash
systemctl --user disable --now eclipsis-bot.service
```

### tmux — alternatywa dla GUI

Ustaw `GEMINI_HEADLESS=false` w `.env`. W terminalu **pulpitu Pi**, po
zatrzymaniu systemd, uruchom:

```bash
cd "$HOME/eclipsis"
nano .env
tmux new-session -s eclipsis "cd \"$HOME/eclipsis\" && exec .venv/bin/python telegram_bot.py"
```

Odłącz terminal: **Ctrl+B, potem D**. Wróć:

```bash
tmux attach-session -t eclipsis
```

Zatrzymaj bota: **Ctrl+C** w sesji. tmux przeżyje odłączenie terminalu,
ale nie reboot ani zakończenie sesji graficznej. Sam tmux uruchomiony
przez SSH nie tworzy pulpitu dla Chromium.

## Troubleshooting

| Problem | Co wkleić | Dalszy krok |
|---|---|---|
| Ollama nie startuje / port zajęty | `sudo lsof -i :11434` | Jeśli działa już Ollama, nie uruchamiaj drugiego `ollama serve`. |
| Ollama connection refused | `sudo systemctl restart ollama` | Potem `curl --fail http://localhost:11434/api/tags`. |
| Model nie znaleziony | `ollama list` | Pobierz tag z `OLLAMA_MODEL`, np. `ollama pull llama3.1:8b`. |
| Brak RAM / bardzo wolno | `free -h` | Zamknij inne aplikacje; nie zakładaj, że inny model 7B rozwiąże OOM. |
| Timeout modelu | `nano "$HOME/eclipsis/.env"` | Ustaw `OLLAMA_TIMEOUT=300`, sprawdź RAM i ponów test adaptera. |
| Chromium nie startuje | `chromium --version; chromedriver --version` | Zgodne główne wersje, aktywny pulpit dla GUI, zwykły użytkownik. |
| Gemini popup/login | `chromium --user-data-dir="$HOME/.local/share/eclipsis-gemini" https://gemini.google.com/app` | Najpierw zatrzymaj bota; zaloguj się ręcznie, zamknij okno, ponów test. |
| Brak autoryzacji Telegram | `nano "$HOME/eclipsis/.env"` | Popraw `TELEGRAM_ALLOWED_USER_ID` i użyj prywatnego czatu. |
| Telegram 409 Conflict | `pgrep -af telegram_bot.py` | Zatrzymaj duplikat pollingu, w tym ewentualny bot Compose. |
| `externally-managed-environment` | `source "$HOME/eclipsis/.venv/bin/activate"` | Instaluj przez `python -m pip` w venv, bez `--break-system-packages`. |

Więcej komend i procedur: [docs/DEBUGGING.md](docs/DEBUGGING.md).
Nie potwierdzamy tu działania na fizycznym Pi: po wykonaniu zanotuj OS,
wersje, tag modelu, RAM, opóźnienia i wynik dwóch `/ask`, bez sekretów.
