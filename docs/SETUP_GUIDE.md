# Instalacja Eclipsis na Raspberry Pi

> **Status:** przewodnik docelowego wdrożenia. Działający `compose.yml` (API + PostgreSQL), `Dockerfile` i `.env.example` znajdują się w katalogu głównym repozytorium — dokładne polecenia uruchomienia i weryfikacji są w `README.md`. Bot Telegram i pozostałe elementy poniżej są jeszcze planowane.

## Wymagania

- Raspberry Pi z 64-bitowym systemem operacyjnym (zalecany Raspberry Pi OS Lite 64-bit) i stabilnym zasilaniem.
- Docker Engine oraz wtyczka Docker Compose.
- Połączenie z internetem dla Telegrama i wybranych źródeł danych.
- Bot Telegram utworzony przez BotFather oraz Telegram `user_id` właściciela.
- Opcjonalne klucze LLM/market-data — tylko dla wybranych providerów.
- Nośnik danych niezawodny; microSD ma ograniczoną trwałość. Rozważ SSD.

## Konfiguracja

1. Sklonuj projekt na Raspberry Pi i przejdź do katalogu wdrożenia.
2. Skopiuj przykładową konfigurację do `.env`, uzupełnij wartości i ustaw prawa dostępu.
3. Wybierz polling (zalecany na prywatnym Pi) lub skonfiguruj webhook z HTTPS.
4. Uruchom bazę, migracje, a następnie aplikację.
5. Zweryfikuj healthcheck, wiadomość testową i kopię zapasową.

Przykładowe zmienne (nazwy do dopasowania do implementacji):

```dotenv
TELEGRAM_BOT_TOKEN=uzupelnij_lokalnie
TELEGRAM_ALLOWED_USER_IDS=123456789
TELEGRAM_MODE=polling
POSTGRES_DB=eclipsis
POSTGRES_USER=eclipsis
POSTGRES_PASSWORD=ustaw_silne_losowe_haslo
DATABASE_URL=postgresql://db:5432/eclipsis
BASE_CURRENCY=PLN
TIMEZONE=Europe/Warsaw
LLM_PROVIDER=
LLM_API_KEY=
```

Nie zapisuj rzeczywistych sekretów do Git. Nie udostępniaj `.env`; dodaj go do `.gitignore`, jeśli nie jest już wykluczony. W Compose preferuj Docker secrets lub plik poza repozytorium, jeśli wspiera to wdrożenie.

## Przykładowy Docker Compose

Poniższy szablon poglądowy: wymaga poprawnych `build`/`image`, healthchecków, secret management i migracji z rzeczywistej aplikacji przed użyciem.

```yaml
services:
  db:
    image: postgres:16
    restart: unless-stopped
    environment:
      POSTGRES_DB: ${POSTGRES_DB}
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U \"$${POSTGRES_USER}\" -d \"$${POSTGRES_DB}\""]
      interval: 10s
      timeout: 5s
      retries: 5

  app:
    build: .
    restart: unless-stopped
    env_file: .env
    depends_on:
      db:
        condition: service_healthy
    # Nie wystawiaj portu na LAN, jeżeli polling nie wymaga HTTP.

volumes:
  postgres_data:
```

Użyj obrazu PostgreSQL zgodnego z architekturą urządzenia; przed aktualizacją major wykonaj kopię i sprawdź procedurę migracji. W produkcyjnym wdrożeniu przypnij obrazy do wersji, a nie do `latest`.

## Uruchomienie (szablon)

```bash
docker compose config
docker compose up -d db
# Wykonaj migracje zgodnie z narzędziem użytym przez aplikację.
docker compose up -d app
docker compose ps
docker compose logs --tail=100 app
```

Nie uruchamiaj aplikacji przed migracjami, chyba że aplikacja bezpiecznie wykonuje je sama. Konkretne polecenie migracji zależy od stosu i nie jest jeszcze zdefiniowane.

## Bezpieczeństwo i utrzymanie

- Nie przekierowuj portów routera do PostgreSQL. Ogranicz dostęp LAN/firewall; dla pollingowego bota nie jest potrzebny publiczny port.
- Ogranicz dostęp bota przez allowlistę Telegram `user_id`.
- Użyj unikalnych, silnych haseł; rotuj tokeny po podejrzeniu wycieku.
- Zapisz kopię bazy na innym urządzeniu i zaszyfruj ją. Przykładowy logiczny dump:

```bash
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > eclipsis-backup.sql
```

Plik kopii może zawierać dane prywatne — przechowuj go bezpiecznie. Regularnie testuj odtworzenie do odrębnej bazy.

- Sprawdzaj `docker compose ps` i logi; nie umieszczaj sekretów w logach.
- Utrzymuj system operacyjny i obrazy aktualne, wykonując kopię przed zmianą.
- Monitoruj miejsce na dysku i temperaturę; Raspberry Pi nie jest niezawodnym jedynym miejscem przechowywania danych.

## Rozwiązywanie problemów

| Objaw | Sprawdź |
|---|---|
| Bot nie odpowiada | Token, dostęp do internetu, tryb polling/webhook, logi aplikacji |
| Brak cen | Skonfigurowany provider, limity/API, symbol i rynek, czas ostatniego odczytu |
| Baza nie startuje | Zmienne środowiskowe, wolumen, wolne miejsce, logi PostgreSQL |
| Przyciski nie działają | Termin ważności, właściciel akcji, obsługa callbacków i idempotencja |
| Czas/alerty są przesunięte | `TIMEZONE` i konfiguracja strefy; zapis w bazie pozostaje UTC |
