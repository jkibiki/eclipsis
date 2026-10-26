# Testy Eclipsis

## Przygotowanie

Z katalogu głównego checkoutu (`$HOME/eclipsis` na Pi), Python 3.11+:

```bash
cd "$HOME/eclipsis"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

`requirements-dev.txt` instaluje także zależności aplikacji. Nie uruchamiaj
plików `test_*.py` bezpośrednio przez `python`: używają pytest i fixtures.

## Polecenia do wklejenia

```bash
# Wszystkie testy
pytest tests/

# Adaptery Gemini API, legacy browser, Ollama i LM Studio
pytest tests/test_llm_services.py -v

# Tylko testy związane z Ollama
pytest tests/test_llm_services.py -k ollama -v

# Przepływ /ask: Gemini API → Ollama → Telegram (atrapy, bez sieci)
pytest tests/test_telegram_bot.py::test_ask_runs_gemini_then_ollama_end_to_end -v

# Integracja cen i bota z API / bazą testową
pytest tests/test_price_integration.py tests/test_telegram_bot.py -v

# Powiadomienia o błędach, retry, progi alertów i health checks
pytest tests/test_error_handling.py -v

# Logowanie na żywo
pytest tests/ -v -s --log-cli-level=DEBUG

# Pokrycie, tak jak w CI
pytest tests/ --cov=main --cov=models --cov=schemas --cov=logging_config --cov=routes --cov=prices --cov-report=term-missing
```

Nie ma katalogu `tests/integration/` ani osobnych
`test_ollama_service.py` / `test_gemini_service.py`; powyżej są rzeczywiste
ścieżki. Testy integracyjne są w istniejących plikach, nie pod osobnym markerem.

## Izolacja i oczekiwany wynik

Sukces: kod wyjścia `0`, podsumowanie `passed` (niektóre testy mogą być
`skipped`, zależnie od dostępnych narzędzi). Domyślnie `conftest.py` tworzy
izolowaną bazę SQLite w pamięci; nie potrzeba PostgreSQL, Ollama, konta
Gemini ani tokena Telegram. Usługi zewnętrzne są zastępowane atrapami.
Fixtures wyłączają pobieranie cen i scheduler, a logowanie API nie zapisuje
do produkcyjnej bazy ani pliku.

Jeśli w środowisku pozostała zmienna bazy testowej, wróć do SQLite:

```bash
unset TEST_DATABASE_URL
pytest tests/
```

Opcjonalne `TEST_DATABASE_URL` musi wskazywać **osobną bazę z `test` w nazwie**.
Każdy test usuwa i odtwarza jej tabele. Nigdy nie używaj bazy portfela.

## Szybki i pełny CI

- `ci-fast.yml`: PR i push na gałęzie inne niż `main`; Python 3.11, SQLite,
  testy API portfela/instrumentów/transakcji/watchlisty, formatowania Telegram
  i konfiguracji CI. Ruff sprawdza lint/format tylko, jeśli jest zainstalowany.
  Bez macierzy, PostgreSQL i pełnego pokrycia — krótka pętla informacji zwrotnej.
- `ci-full.yml`: push na `main`, codziennie o 02:23 UTC i ręcznie.
  Wywołuje istniejący `tests.yml`: pełny zestaw na PostgreSQL oraz Pythonie
  3.11/3.12, podsumowanie pokrycia i artefakty coverage/JUnit przez 14 dni.
- Zmiany wyłącznie w Markdown lub `docs/` pomijają CI na push/PR; pełny
  harmonogram i ręczne uruchomienie nadal działają. Wdrożenie pozostaje bez zmian.

Podczas pracy wybieraj pojedynczy przypadek lub moduł z poleceń powyżej.
Nie powtarzaj pełnego zestawu po każdej edycji; rozszerz sprawdzanie przy
zmianach współdzielonych interfejsów, konfiguracji lub modeli danych.
Na końcu zadania uruchom pełny zestaw, jeśli uzasadnia to ryzyko, i podaj
w podsumowaniu wykonane oraz pominięte sprawdzenia.

## Testy na fizycznym Pi

pytest nie potwierdza logowania, zgodności drivera ARM, selektorów aktualnego
Gemini ani wydajności modelu. Ręczne testy HTTP Ollama, Selenium, Gemini
i dwóch kolejnych `/ask` są w
[SETUP_RASPBERRY_PI.md](../SETUP_RASPBERRY_PI.md#step-5-testing).
Wykonuj je osobno, bez danych prywatnych.

Przy awarii: [DEBUGGING.md](../docs/DEBUGGING.md). Nie publikuj tokenów,
pełnego `.env`, profilu Chromium ani nieoczyszczonych logów DEBUG.
