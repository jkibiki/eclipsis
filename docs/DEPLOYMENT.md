# Deployment Eclipsis na Raspberry Pi

> **Status:** projekt docelowego wdrożenia. Repozytorium zawiera dokumentację, a nie gotową aplikację, obrazy kontenerów, pliki systemd ani workflow deploymentu. Wszystkie nazwy poleceń, ścieżki i jednostki poniżej są przykładami do dopasowania po implementacji. Nie uruchamiaj ich bez sprawdzenia.

## Architektura wdrożenia

Na MVP zalecane jest Docker Compose i jeden proces aplikacji, który może obsługiwać API, bota i zadania kolektora. Jeśli te komponenty będą osobnymi procesami, uruchamiaj tylko wybrany model zarządzania:

```text
GitHub (chroniona gałąź)
       │ push/merge
       ▼
Self-hosted Actions Runner ── build / test / deploy
       │
       ▼
Raspberry Pi
  ├── Eclipsis API
  ├── Telegram bot
  ├── collector / scheduler
  └── PostgreSQL + trwały wolumen
```

Runner na urządzeniu daje workflow dostęp do hosta. Używaj go wyłącznie dla zaufanych workflow i chronionej gałęzi; nigdy nie uruchamiaj na nim kodu z nieznanych forków. Alternatywnie GitHub-hosted runner może zbudować obraz, a Pi pobierać go z rejestru. To ogranicza uprawnienia runnera na Pi, ale wymaga bezpiecznego dostarczenia obrazu.

## Wymagania początkowe

1. Raspberry Pi OS Lite 64-bit, aktualizacje systemu, stabilne zasilanie i najlepiej SSD.
2. Dostęp SSH ograniczony do zaufanych kluczy i sieci; firewall, brak publicznego portu PostgreSQL.
3. Osobny użytkownik systemowy do wdrożeń/aplikacji z minimalnymi uprawnieniami.
4. Docker Engine i wtyczka Compose, jeśli wybrano kontenery.
5. Bot Telegram, identyfikator dozwolonego użytkownika oraz tylko te klucze API, których rzeczywiście używa aplikacja.
6. Skonfigurowany backup na innym urządzeniu i sprawdzona procedura odtworzenia.

## Struktura repozytorium (propozycja)

```text
.
├── docs/
├── src/                    # kod aplikacji — do ustalenia
├── tests/
├── Dockerfile              # jeśli wdrożenie kontenerowe
├── compose.yaml            # przykładowy runtime Compose
├── .env.example            # wyłącznie nazwy i niesekretne wartości przykładowe
└── .github/
    └── workflows/
        └── deploy.yml
```

Nie commituj `.env`, tokenów, kluczy prywatnych, dumpów bazy ani danych użytkownika. Nazwy modułów i katalogów dopasuj do rzeczywistej implementacji.

## Self-hosted GitHub Actions Runner

1. Utwórz dedykowanego użytkownika runnera na Pi. Nie uruchamiaj runnera jako `root`.
2. W GitHub dodaj runnera do repozytorium lub — bezpieczniej przy wielu projektach — do dedykowanej grupy runnerów.
3. Postępuj zgodnie z aktualną instrukcją **Settings → Actions → Runners → New self-hosted runner**. Pobieraj tylko oficjalny pakiet, sprawdź sumę kontrolną i skonfiguruj runner jako usługę.
4. Ogranicz workflow do chronionej gałęzi `main`; wymagaj review i kontroli zmian w `.github/workflows/`.
5. Ogranicz token `GITHUB_TOKEN` do minimalnych uprawnień. Nie uruchamiaj workflow deploymentowego dla `pull_request` z forków.
6. Zaktualizuj runner i system operacyjny. Runner powinien mieć dostęp tylko do potrzebnych katalogów i usług.

Runner wykonujący workflow na tym samym Pi może uruchomić polecenia z repozytorium z uprawnieniami swojego konta. Dla silniejszej izolacji buduj na GitHub-hosted runnerze, publikuj obraz do prywatnego rejestru i pozwól Pi wykonywać ograniczone pobranie/aktualizację.

## Workflow GitHub Actions

Poniższy `deploy.yml` to szkic do repozytorium z gotowym `compose.yaml`. Dodaj testy i budowę obrazu zgodne z użytym stosem. `concurrency` ogranicza równoległe deploymenty; `timeout-minutes` chroni przed zawieszonym jobem.

```yaml
name: Deploy

on:
  push:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read

concurrency:
  group: eclipsis-production
  cancel-in-progress: false

jobs:
  deploy:
    # Runner musi mieć zaufane pochodzenie i być przeznaczony do tego deploymentu.
    runs-on: [self-hosted, linux, ARM64, eclipsis-pi]
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4

      - name: Validate Compose configuration
        run: docker compose -f compose.yaml config --quiet

      - name: Deploy
        run: |
          docker compose -f compose.yaml pull
          docker compose -f compose.yaml up -d --remove-orphans
          docker compose -f compose.yaml ps
```

Przypnij akcje do pełnych SHA zatwierdzonych wersji zgodnie z polityką repozytorium. W tym przykładzie `pull` zakłada obrazy w rejestrze; przy lokalnym `build:` zastąp go odpowiednim krokiem budowy dla architektury Pi. Dodaj migracje jako jawny, kontrolowany krok przed uruchomieniem nowej aplikacji. Nie uruchamiaj destrukcyjnych migracji bez backupu i planu wycofania.

### Konfiguracja GitHub Secrets

Dodaj wymagane wartości w **Settings → Secrets and variables → Actions** jako secrets, nie jako zmienne publiczne. Przykładowe nazwy (dopasuj do aplikacji):

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ALLOWED_USER_IDS`
- `DATABASE_URL` lub osobne dane bazy
- `FRED_API_KEY`, `ALPHA_VANTAGE_API_KEY`, `NEWS_API_KEY` — tylko jeśli używane
- `LLM_API_KEY` — tylko jeśli skonfigurowano zewnętrzny model
- `SEC_USER_AGENT` — jeśli adapter SEC tego wymaga

W trybie self-hosted sekret może być dostępny procesom na urządzeniu; ogranicz liczbę administratorów repozytorium, zabezpiecz konto runnera i unikaj drukowania środowiska. Nie przekazuj sekretów w argumentach poleceń ani nie zapisuj ich do artefaktów/logów.

Praktyczniej przechowywać produkcyjny plik `.env` na Pi poza checkoutem, np. `/etc/eclipsis/eclipsis.env` z prawami `0600`, właścicielem `root` lub dedykowanym użytkownikiem i bez kopii w repo. Jeśli workflow ma go aktualizować, rób to kontrolowanym sposobem i nie wypisuj zawartości w logu. Rozważ Docker secrets, jeśli aplikacja je obsługuje.

## Docker i Docker Compose

Zalecana ścieżka na MVP. Przykład jest szkieletem: obraz aplikacji, komenda uruchomieniowa, migracje i healthcheck zależą od implementacji. Przypinaj wersje obrazów; nie używaj `latest` w produkcji.

```yaml
services:
  db:
    image: postgres:16
    restart: unless-stopped
    env_file: /etc/eclipsis/db.env
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U \"$${POSTGRES_USER}\" -d \"$${POSTGRES_DB}\""]
      interval: 10s
      timeout: 5s
      retries: 5
    # Bez ports: PostgreSQL nie musi być dostępny z LAN/internetu.

  app:
    image: ghcr.io/OWNER/eclipsis:VERSION
    restart: unless-stopped
    env_file: /etc/eclipsis/eclipsis.env
    depends_on:
      db:
        condition: service_healthy
    # Dodaj healthcheck po zdefiniowaniu endpointu/komendy health.

volumes:
  postgres_data:
```

Zastąp `OWNER` i `VERSION` rzeczywistymi wartościami. `DATABASE_URL` wewnątrz sieci Compose powinien wskazywać usługę `db`, a nie `localhost`. Sprawdź, czy wybrany obraz PostgreSQL i aplikacji obsługuje architekturę Pi (`arm64`). Wolumen bazy musi przetrwać wymianę kontenera. Nie używaj `docker compose down -v` podczas zwykłego deploymentu — usuwa wolumeny.

Przed wdrożeniem:

```bash
docker compose config --quiet
docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail=100 app
```

Konkretną komendę migracji dodaj dopiero po wyborze frameworka migracji. Jeśli migracje nie są automatycznie bezpieczne i idempotentne, wykonuj je jako oddzielny, kontrolowany krok.

## Systemd (alternatywa dla Compose)

Systemd jest odpowiedni, gdy aplikację instalujesz bezpośrednio w systemie. Użyj go **zamiast** Compose do zarządzania tymi samymi procesami — nie uruchamiaj jednocześnie dwóch kopii collectora/bota. PostgreSQL może pozostać usługą systemową. Każda jednostka poniżej wymaga dopasowania komendy, ścieżki, użytkownika i środowiska do aplikacji.

Przykład `/etc/systemd/system/eclipsis-api.service`:

```ini
[Unit]
Description=Eclipsis API
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=simple
User=eclipsis
Group=eclipsis
WorkingDirectory=/opt/eclipsis/current
EnvironmentFile=/etc/eclipsis/eclipsis.env
ExecStart=/opt/eclipsis/venv/bin/python -m eclipsis.api
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Jeśli projekt rozdzieli procesy, utwórz analogiczne jednostki `eclipsis-bot.service` i `eclipsis-collector.service`, każdą z dedykowaną komendą, uprawnieniami oraz zależnościami. Nie uruchamiaj dwóch schedulerów, jeśli zadania nie są idempotentne.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now eclipsis-api.service
sudo systemctl status eclipsis-api.service
```

## Proces deploymentu

1. Zmiana trafia do review i chronionej gałęzi.
2. CI uruchamia testy i walidacje; workflow deploymentowy działa tylko dla zaufanego źródła.
3. Przed migracją lub zmianą bazy wykonywany jest i weryfikowany backup.
4. Pobierana/budowana jest przypięta wersja obrazu dla ARM64 albo przygotowywane wydanie aplikacji.
5. Wykonywane są migracje w zaplanowanej kolejności.
6. Uruchamiana jest nowa wersja i sprawdzany healthcheck, status procesu oraz logi.
7. Po walidacji oznacz wydanie użytym numerem/tagiem. Przy błędzie wróć do poprzedniej wersji zgodnie z procedurą rollbacku.

## Monitoring i logi

- Docker: `docker compose ps`, `docker compose logs -f --tail=100 app`, `docker stats`.
- Systemd: `systemctl status eclipsis-api`, `journalctl -u eclipsis-api -f`.
- Sprawdzaj healthcheck API, ostatni udany odczyt collectora, wiek danych rynkowych, błędy Telegrama/API dostawców, miejsce na dysku, temperaturę i pamięć.
- Rotuj logi i ogranicz ich retencję. Nie loguj tokenów, kluczy ani pełnej treści prywatnych rozmów.
- Alarmuj o nieudanym backupie i braku świeżych danych, nie tylko o awarii procesu.
- Przechowuj backup na innym urządzeniu/nośniku; regularnie wykonuj próbne odtworzenie.

## Rollback

1. Wstrzymaj ponowne deploymenty i sprawdź logi oraz stan healthchecka.
2. Przywróć poprzedni, przypięty tag obrazu/release i uruchom ponownie usługę.
3. Jeśli wdrożenie zmieniało schemat, oceń kompatybilność poprzedniej aplikacji. Preferuj migracje rozszerzające (najpierw kompatybilne pola, potem późniejsze usunięcia).
4. Przy uszkodzeniu danych przywróć backup do kontrolowanego środowiska/volumenu zgodnie z udokumentowaną procedurą. Nie nadpisuj działającej bazy przed potwierdzeniem kopii.
5. Potwierdź healthcheck, dostęp bota i świeżość danych; zapisz przyczynę i zapobiegawcze działanie.

Szkic ręcznego powrotu obrazu:

```bash
# Ustaw w compose.yaml poprzedni, konkretny tag obrazu (nie "latest").
docker compose pull app
docker compose up -d app
docker compose ps
docker compose logs --tail=100 app
```

Samo cofnięcie kodu nie cofa migracji bazy. Przy niekompatybilnym schemacie wymagane jest osobne, przetestowane odtworzenie backupu.

## Koszt i wydajność

| Wariant | Koszty | Zalety / ograniczenia |
|---|---|---|
| Raspberry Pi + Docker Compose | Sprzęt, zasilanie, SSD i backup; poza tym zwykle brak kosztu hostingu | Prosty deployment i izolacja procesów; ograniczone CPU/RAM oraz zależność od łącza i zasilania |
| Raspberry Pi + systemd | Podobny koszt sprzętu; administracja systemem i środowiskiem aplikacji | Mniej warstw; większa odpowiedzialność za zależności, izolację i aktualizacje |
| Self-hosted Actions Runner na Pi | Bez osobnego runnera hostowanego; własne utrzymanie i ryzyko bezpieczeństwa | Wygodny deployment, ale workflow otrzymuje dostęp do urządzenia |
| GitHub-hosted runner + registry | Limity/minuty Actions i ewentualny koszt rejestru/transferu | Lepsza izolacja buildu; wymaga bezpiecznego pullu przez Pi i obrazu ARM64 |

Rzeczywisty koszt danych rynkowych, newsów i LLM zależy od planów dostawców i wolumenu. Ogranicz odpytywanie, cache’uj zgodnie z licencją i monitoruj limity. Na Pi testuj zużycie pamięci, czas startu, wzrost bazy i temperaturę przy kolektorze.

## Troubleshooting

| Objaw | Sprawdź |
|---|---|
| Runner offline | Usługę runnera, sieć/DNS, aktualizacje systemu oraz stan rejestracji runnera |
| Workflow nie znajduje runnera | Etykiety `runs-on`, architekturę (`ARM64`) i czy runner jest przypisany do właściwej grupy |
| `exec format error` | Czy obraz jest zbudowany dla ARM64; sprawdź manifest obrazu przed deploymentem |
| Kontener nie łączy się z bazą | Nazwę usługi w Compose, sieć, healthcheck i `DATABASE_URL` (nie `localhost`) |
| Sekrety nie są widoczne | Ustawienia środowiska/repo, nazwy secrets i zakres joba; nie diagnozuj przez wypisywanie wartości |
| Restart loop | `docker compose logs` lub `journalctl`, konfigurację, migracje, uprawnienia i dostępność DB |
| Brak miejsca na dysku | Rozmiar bazy, logi, stare obrazy i backupy; usuwaj tylko po sprawdzeniu, nie kasuj wolumenu danych |
| Bot przestał odpowiadać po deployu | Token, allowlistę użytkowników, łączność HTTPS i tryb polling/webhook; sprawdź, czy nie działa drugi proces bota |
| Deployment nie może pobrać obrazu | Uwierzytelnienie rejestru, nazwę/tag obrazu, architekturę i łączność Pi |

## Przydatne źródła

- [GitHub: self-hosted runners](https://docs.github.com/actions/hosting-your-own-runners)
- [GitHub: używanie secrets w Actions](https://docs.github.com/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions)
- [GitHub: hardening bezpieczeństwa Actions](https://docs.github.com/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions)
- [Docker Compose — dokumentacja](https://docs.docker.com/compose/)
- [Docker — multi-platform builds](https://docs.docker.com/build/building/multi-platform/)
- [systemd — dokumentacja](https://www.freedesktop.org/software/systemd/man/)
- [Raspberry Pi OS — dokumentacja](https://www.raspberrypi.com/documentation/computers/os.html)
- [PostgreSQL — backup i restore](https://www.postgresql.org/docs/current/backup.html)
