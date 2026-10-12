# Debugowanie MVP na Raspberry Pi

Polecenia zakładają checkout `$HOME/eclipsis` i instalację z
[pełnego przewodnika](../SETUP_RASPBERRY_PI.md). Nie uruchamiaj drugiego
bota podczas diagnozy. Zatrzymaj aktualny proces przez Ctrl+C, usługę
przez polecenie poniżej albo bota Compose, jeśli go używasz:

```bash
systemctl --user stop eclipsis-bot.service
```

```bash
docker compose --profile telegram stop telegram
```

## 1. Logi i stan

```bash
cd "$HOME/eclipsis"
source .venv/bin/activate
tail -n 100 logs/bot.log
tail -n 100 logs/web_search.log
tail -n 100 logs/llm.log
tail -n 100 logs/bot_errors.log
systemctl --user status eclipsis-bot.service --no-pager
journalctl --user -u eclipsis-bot.service -n 100 --no-pager
```

Bot/AI zapisuje rotowane logi JSON w `LOG_DIR` (domyślnie `./logs`).
`bot.log`, `web_search.log` i `llm.log` zawierają działania i opóźnienia,
`bot_errors.log` błędy
z komponentem, typem, przyczyną, czasem i request ID.
Pliki pojawiają się po inicjalizacji logowania.
API ma osobną konfigurację — patrz [LOGGING.md](LOGGING.md).

Na czas diagnozy zmień `LOG_LEVEL=DEBUG` w `.env` i ponownie uruchom bota:

```bash
nano "$HOME/eclipsis/.env"
python telegram_bot.py
```

Po diagnozie wróć do `INFO`. Przed udostępnieniem logów usuń tokeny,
identyfikatory użytkownika, pytania, odpowiedzi i dane portfela.
Nie wypisuj `.env` ani cookies.

## 2. Ollama nie startuje / port 11434 zajęty

```bash
sudo lsof -i :11434
systemctl status ollama --no-pager
journalctl -u ollama -n 50 --no-pager
curl --fail --show-error http://localhost:11434/api/tags
```

Jeśli API odpowiada, serwer już działa — nie uruchamiaj `ollama serve`.
Jeżeli usługa padła:

```bash
sudo systemctl restart ollama
curl --fail --show-error http://localhost:11434/api/tags
```

Nie zabijaj nieznanych procesów i nie otwieraj portu na `0.0.0.0`.
Bot na hoście używa `localhost`; bot w kontenerze nie widzi hosta pod
tym adresem. Dla przeglądarkowego MVP używaj bota na hoście.

## 3. Brak modelu / nieukończone pobieranie

```bash
ollama list
ollama pull llama3.1:8b
nano "$HOME/eclipsis/.env"
```

Tag `OLLAMA_MODEL` musi dokładnie odpowiadać pobranemu modelowi.
Ponowne `pull` pozwala dokończyć pobieranie; nie trzeba usuwać modelu.
Llama 2 7B nie jest Llama 3.1 8B.

## 4. OOM, timeout lub przegrzewanie Pi

```bash
free -h
df -h "$HOME"
ps -eo pid,comm,%mem,%cpu --sort=-%mem | head -15
journalctl -k -n 100 --no-pager
command -v vcgencmd >/dev/null && vcgencmd measure_temp
```

Szukaj `out of memory` / `Killed process` w logach kernela. Zamknij
niepotrzebne aplikacje, zapewnij chłodzenie i zasilanie. Jeśli model
odpowiada, ale zbyt wolno, ustaw `OLLAMA_TIMEOUT=300` i ponów test adaptera.
Sam większy timeout nie naprawia OOM. Zmiana na inny model 7B nie gwarantuje
mniejszego RAM. Jeśli świadomie wybierasz mniejszy model:

```bash
ollama pull llama3.2:3b
nano "$HOME/eclipsis/.env"
```

Ustaw `OLLAMA_MODEL=llama3.2:3b`, potem powtórz test adaptera i oceń
jakość odpowiedzi. Nie dodawaj dużego swapu na kartę SD bez oceny zużycia.

## 5. Chromium / ChromeDriver

```bash
uname -m
command -v chromium
command -v chromedriver
chromium --version
chromedriver --version
sudo apt-get update
sudo apt-get install -y chromium chromium-driver
printf 'DISPLAY=%s\nWAYLAND_DISPLAY=%s\n' "$DISPLAY" "$WAYLAND_DISPLAY"
```

`SessionNotCreated` często oznacza niezgodną główną wersję drivera,
niewłaściwą architekturę albo profil używany przez inny proces.
W `.env` zostaw puste `CHROMIUM_BINARY` / `CHROMEDRIVER_PATH` dla
autodetekcji albo ustaw absolutne ścieżki z `command -v`.
Nie stosuj `--no-sandbox`, `sudo chromium` ani drivera x86.

`GEMINI_HEADLESS=false` wymaga pulpitu **tego samego użytkownika**.
SSH, tmux i systemd nie tworzą sesji GUI. Dla usługi bez pulpitu ustaw
`GEMINI_HEADLESS=true` i najpierw sprawdź test Gemini na żywo.

## 6. Gemini login, popup, CAPTCHA lub timeout

Zatrzymaj bota i zamknij przeglądarki używające dedykowanego profilu:

```bash
pgrep -af chromium
chromium --user-data-dir="$HOME/.local/share/eclipsis-gemini" \
  https://gemini.google.com/app
```

Zaloguj się ręcznie, sprawdź zgody, limity konta i zwykłe pytanie.
Zamknij całe okno przed restartem bota. `GEMINI_PROFILE_DIR` musi być
absolutną ścieżką tego samego profilu, nie dosłownym `$HOME` lub `~`.
Nie usuwaj plików blokad podczas pracy Chromium i nie kasuj profilu,
bo utracisz sesję. CAPTCHA/blokada dostawcy to bloker, nie coś do obchodzenia.
Gdy ręczne pytanie działa, ale adapter nie — sprawdź logi i aktualny DOM;
zwiększenie `GEMINI_TIMEOUT` nie naprawi zmienionych selektorów.

## 7. Telegram nie odpowiada / brak autoryzacji

```bash
cd "$HOME/eclipsis"
source .venv/bin/activate
nano .env
python telegram_bot.py
```

Sprawdź token od BotFather i **`TELEGRAM_ALLOWED_USER_ID`** od userinfobot
(dodatnia liczba, nie nazwa użytkownika ani ID grupy). Użyj prywatnego
czatu i wyślij `/start`. Błędny/ujawniony token unieważnij w BotFather.
Nie testuj tokena przez URL `curl`: może trafić do historii lub listy procesów.

`409 Conflict` oznacza zwykle dwa procesy pollingu:

```bash
pgrep -af telegram_bot.py
systemctl --user status eclipsis-bot.service --no-pager
tmux list-sessions
docker compose --profile telegram ps
```

Zatrzymaj duplikat wybraną metodą. Nie włączaj jednocześnie systemd,
tmux, ręcznego procesu i profilu Compose dla tego samego tokena.

## 8. API portfela niedostępne

`/ask` nie wymaga backendu; `/health`, `/portfolio` i `/watchlist` go wymagają.
Przy backendzie Compose:

```bash
cd "$HOME/eclipsis"
docker compose ps
docker compose logs --tail=50 db api
curl --fail --show-error http://127.0.0.1:8000/health
curl --fail --show-error http://127.0.0.1:8000/db-check
```

Na hoście `BACKEND_BASE_URL=http://127.0.0.1:8000`; `http://api:8000`
działa wyłącznie wewnątrz sieci Compose. `/health` nie sprawdza bazy,
dlatego sprawdź także `/db-check`. Nie usuwaj wolumenu PostgreSQL
(`docker compose down -v`) jako metody naprawy.

## 9. pip / pytest nie działa

```bash
cd "$HOME/eclipsis"
python3 -m venv .venv
source .venv/bin/activate
python --version
python -m pip install -r requirements-dev.txt
python -m pytest tests/test_llm_services.py -v
```

`externally-managed-environment`: aktywuj venv, nie używaj `sudo pip` lub
`--break-system-packages`. Brak modułu pytest: instaluj requirements-dev,
nie tylko requirements. Szczegóły izolacji bazy: [tests/README.md](../tests/README.md).

## 10. Oczekiwane powiadomienia o błędach

Bot wysyła komunikat po wykryciu błędu usługi (czyli np. po upływie
timeoutu, nie od razu po wyświetleniu popupu). Retry dotyczy błędów
przejściowych, nie logowania. Alert administratora pojawia się po
przekroczeniu `ERROR_ALERT_THRESHOLD`, najwyżej raz na godzinę.
Jeśli Telegram/sieć lub cały proces Pi nie działa, wiadomość nie może
zostać dostarczona — sprawdź lokalne logi i systemd.
Szczegóły: [ERROR_HANDLING.md](ERROR_HANDLING.md).
