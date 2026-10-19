# Ollama + Qwen2.5 na Raspberry Pi

**Status: instrukcja do wykonania przez operatora, nie potwierdzenie instalacji.**
Wyniki zapisuj w [MVP_STATUS.md](MVP_STATUS.md).
Model interpretera: `qwen2.5:1.5b` (oficjalny Q4_K_M, 986 MB na dysku).
Lokalny model nie pobiera newsów. Interpreter używa krótkiego promptu i
natywnego `format: "json"`; pozostałe użycia LLM zachowują format tekstowy.

## 1. Sprawdź sprzęt

W terminalu Pi:

```bash
uname -m
getconf LONG_BIT
free -h
df -h "$HOME"
```

Zapisz model Pi, system, architekturę, RAM i wolne miejsce. Sprawdź wsparcie
64-bitowego systemu ARM w aktualnej dokumentacji
[Ollama Linux](https://docs.ollama.com/linux).
Qwen 1.5B Q4 zajmował około 1.17 GB RAM na testowanym Pi 4 GB;
Chromium również zużywa pamięć. Nie zakładaj, że Pi z 8 GB RAM wystarczy
przy dowolnym kontekście. Monitoruj pamięć, temperaturę i czas odpowiedzi.
Jeśli model się nie mieści, zapisz bloker; nie zmieniaj modelu bez uzgodnienia.
Na tym sprzęcie pełny schemat interpretera przekraczał timeout 120 s.
Po skróceniu promptu i włączeniu JSON trzy próby zajęły 29-55 s, bez
wykonywania operacji portfela. Nie jest to gwarancja szybkości ani jakości.

## 2. Zainstaluj i uruchom

Użyj oficjalnej instrukcji dla wspieranej architektury. Opcja instalatora:

```bash
curl -fsSL https://ollama.com/install.sh -o /tmp/ollama-install.sh
less /tmp/ollama-install.sh
# Uruchom dopiero po sprawdzeniu pochodzenia i treści:
sh /tmp/ollama-install.sh
ollama --version
systemctl status ollama --no-pager
```

Jeśli instalacja utworzyła usługę systemd, ale nie jest uruchomiona:

```bash
sudo systemctl enable --now ollama
```

Bez usługi systemd można uruchomić `ollama serve` w osobnym terminalu.
Nie uruchamiaj drugiego serwera na zajętym porcie. Domyślny lokalny endpoint
to `http://localhost:11434`; nie wystawiaj niechronionego API na LAN/Internet.
Nie konfiguruj `OLLAMA_HOST=0.0.0.0` jako obejścia problemu z połączeniem.

## 3. Pobierz model i sprawdź API

Zapoznaj się z licencją modelu przed pobraniem:
[qwen2.5:1.5b](https://ollama.com/library/qwen2.5:1.5b).

```bash
ollama pull qwen2.5:1.5b
ollama list
curl --fail --show-error http://localhost:11434/api/tags
curl --fail --show-error --max-time 300 \
  http://localhost:11434/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen2.5:1.5b","prompt":"Odpowiedz po polsku jednym zdaniem: do czego służy dywersyfikacja?","stream":false}'
```

Sukces: model jest widoczny, `/api/generate` zwraca JSON z niepustym
`response` i zakończoną generacją (`done: true`). Sam HTTP 200 nie wystarcza.
Pierwszy request może ładować model długo; 300 s to limit testu, nie
obietnica wydajności. Zapisz czas pierwszego i kolejnego zapytania oraz RAM.

Przetestuj formatowanie przykładowego tekstu bez danych prywatnych:
zachowanie dat/źródeł, brak dopisanych faktów, zwięzły język polski.
Docelowy klient będzie używał `httpx`, jawnych timeoutów i `stream: false`.

`deploy/93-local-model.conf` ustawia `OLLAMA_MODEL=qwen2.5:1.5b` dla bota
hostowego; workflow instaluje zarządzany drop-in. Prywatny plik środowiska
powinien wskazywać ten sam model dla CLI. Zmiana modelu wymaga restartu bota.
Samo `ollama serve` nie ładuje modelu do RAM; pierwsza generacja może go
załadować, a czas utrzymania określa Ollama. Nie dodano preloadu ani zmiany
serwerowego keep_alive w ramach tej wymiany.

## 4. GUI Pi a Docker

Obecny bot działa również w Compose. `localhost` wewnątrz jego kontenera
nie oznacza hosta Pi. Pierwszy test usług wykonaj na hoście w sesji GUI
z dostępem do lokalnego Ollama. Sposób połączenia kontenera z usługą hosta
trzeba zaprojektować osobno: nie otwieraj API ani socketów GUI publicznie.
Ten poradnik nie zmienia `compose.yml` i nie instaluje nic automatycznie.

## Diagnostyka i przekazanie

- Connection refused: sprawdź `systemctl status ollama`, port i
  `journalctl -u ollama --no-pager -n 50` (nie publikuj prywatnych treści).
- Brak modelu: sprawdź `ollama list` oraz ukończenie pobierania.
- Brak RAM / timeout: sprawdź `free -h`, obciążenie i wielkość kontekstu;
  nie zwiększaj limitów ani swapu bez oceny ryzyka dla Pi.
- Zapisz w stanie: wersję Ollama, tag/identyfikator modelu z `ollama list`,
  datę, wyniki API, opóźnienia, pamięć i blokery. Bez tokenów lub treści pytań.
