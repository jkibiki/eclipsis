# MVP Status

Ostatnia aktualizacja: 2026-10-15.
**Następne zadanie: zdecydować o billing dla Google Search grounding (aktualne wiadomości w `/ask`).**
Ten plik jest trwałym źródłem stanu projektu, nie automatycznie aktualizowanym
cache. Po każdej sesji zapisujemy tu wynik, dowody, blokery i następny krok.

## Decyzje

- `/ask` korzysta z **Gemini Developer API Free Tier**; modele z jednej listy
  `GEMINI_API_MODELS=gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite`,
  iterowanej po kolei. Bez Google Search (Free Tier zwraca 429) — odpowiedzi nie
  zawierają bieżących wiadomości. Selenium/Chromium pozostaje tylko jawnym,
  nieużywanym silnikiem `gemini_browser`.
- Formatowanie lokalnym LLM (Ollama/Bielik) jest **tymczasowo wyłączone**
  (`LOCAL_LLM_ENGINE=none`); bot wysyła surową odpowiedź Gemini.
- Pierwszy interfejs: `/ask <pytanie>` w istniejącym bocie Telegram.
- Przykład: „Dlaczego kurs PKO BP spadał ostatni tydzień, co mówią rynki?”.
- Nie implementujemy teraz schedulera, pamięci rozmów ani zapisu raportów.
- Instalacja na Pi i testy live należą do operatora; agent nie może oznaczać
  ich jako ukończonych na podstawie samej dokumentacji lub mocków.

## Ukończone

- [x] Istnieją API portfela/watchlisty, PostgreSQL i obsługa backupu OneDrive.
- [x] Istnieje bot: portfolio, watchlista, healthcheck, autoryzacja i potwierdzenia.
- [x] Istnieją DTO analityczne i stuby w `briefing/` — to nie działający LLM.
- [x] Zapisano funkcje, architekturę, plan, instrukcje agenta i poradniki setupu.
- [x] Dodano `services/llm/`: kontrakty, Gemini/consumer Copilot, Ollama/LM Studio,
  fabryki `.env`, fallback oraz strukturalne, redagowane logi komponentów.
- [x] Dodano `/ask` z autoryzacją, formatowaniem i dzieleniem odpowiedzi.
  Setup i rozszerzanie: [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md).
- [x] Obsługa błędów `/ask`: typowane wyjątki, natychmiastowe powiadomienia
  Telegram, `bot_errors.log`, retry z backoffem, alert admina, health check,
  `/status`. Opis: [ERROR_HANDLING.md](ERROR_HANDLING.md).
- [x] Adapter Gemini API (`GeminiAPIWebSearchEngine`): lista modeli iterowana przy
  timeout/5xx/404/429, aktualna data w prompcie, opcjonalny Google Search
  (`GEMINI_API_GOOGLE_SEARCH`), błędy z komunikatem Google, 5xx jako przejściowe.
- [x] Dzienny limit zapytań do Gemini (`GEMINI_API_DAILY_LIMIT`, domyślnie 100):
  licznik w tabeli `api_usage`, sprawdzany przed każdym wywołaniem API; po
  przekroczeniu lub przy niedostępnej bazie pytanie nie trafia do Google.
  Dzień odnawia się o północy `America/Los_Angeles` (PST/PDT, z uwzględnieniem
  zmiany czasu), zgodnie z oknem RPD Google.

Powyższy stan kodu sprawdzono w repozytorium; nie jest dowodem aktualnego
stanu usług ani odtworzenia backupu na Pi.

## W toku

- Przygotowanie instalacji Ollama przez operatora; brak potwierdzenia instalacji.

## Blokery i niewiadome

- 2026-10-13, gothampi, test wszystkich modeli tekstowych z `ListModels`:
  `gemini-2.5-flash`/`-lite` → 404 („no longer available to new users”);
  Google Search → 429 na **każdym** modelu (Free Tier, wg cennika „Not available”).
  Aktualne wiadomości wymagają billing (5000 darmowych wyszukiwań/mies. dla Gemini 3+).
- Ollama + `bielik-1.5b` na Pi przekroczyła timeout 120 s przy formatowaniu.
- Nie znamy modelu Pi, RAM, wolnego dysku ani rzeczywistej szybkości Llama 8B.
- Na Pi potwierdzono zgodność Chromium 154.0.8037.92 z ChromeDriver
  154.0.8037.92 oraz Selenium 4.51.0. Krótki prompt działa, a odpowiedź
  dwuzdaniowa zajęła 24,6 s. Timeout Gemini wynosi 90 s; dodano retry
  odczytu po rerenderze DOM. 2026-10-13: log live z hostowej usługi wykazał
  brak odpowiedzi/aktywnego generowania, ukryty link ServiceLogin i widoczny
  przycisk „Sign in”; detektor logowania rozszerzono na widoczne kontrolki.
- Gemini może wymagać logowania, zmienić DOM, odmówić researchu lub ograniczyć
  dostęp. Przed automatyzacją operator sprawdza aktualne warunki usługi.
- Nie potwierdzono Ollama, modelu ani endpointu `localhost:11434`.
- Implementacja może powstawać z mockami, ale test live zależy od obu setupów.

## Plan realizacji

Estymaty to orientacyjny czas pracy, bez pobierania modelu i diagnozy sprzętu.

### Faza 1 — infrastruktura i usługi

**1.1 Ollama + Llama 8B — operator, potem dopracowanie przez agenta; 1–2 h**

- [ ] Zainstalować Ollama według [OLLAMA_SETUP.md](OLLAMA_SETUP.md).
- [ ] Pobrać `llama3.1:8b`; sprawdzić RAM, dysk i czas odpowiedzi.
- [ ] Sprawdzić `/api/tags` i `/api/generate` prostym pytaniem.
- [ ] Zapisać wersję, model, datę testu i wynik poniżej.

**1.2 Chromium + Selenium — operator + agent; 30–60 min**

- [ ] Sprawdzić Chromium i dopasowany ChromeDriver na Pi.
- [ ] Zainstalować Selenium w środowisku Python, później przypiąć sprawdzoną
  wersję w zależnościach projektu po kontroli podatności.
- [ ] Przejść test GUI i inspekcję strony z [SELENIUM_SETUP.md](SELENIUM_SETUP.md).
- [ ] Ręcznie zalogować Gemini Free w dedykowanym profilu; sprawdzić źródła.

**1.3 Architektura usług — agent; 2–3 h**

- [ ] Utworzyć `services/gemini_service.py`: inicjalizacja GUI, wysłanie
  pytania, oczekiwanie na nową zakończoną odpowiedź, ekstrakcja tekstu.
- [ ] Utworzyć `services/local_llm_service.py`: `httpx`, `/api/generate`,
  `stream: false`, model, jawne instrukcje formatowania i walidacja wyniku.
- [ ] Ocenić istniejące DTO `briefing/schemas.py`; dodać tylko brakujące
  modele wejścia/wyjścia w `schemas.py`, bez dublowania kontraktów.
- [ ] Dodać konfigurowalne limity czasu, rozmiaru wejścia/wyjścia i kolejki,
  ograniczone retry błędów przejściowych, cleanup sterownika/klienta.
- [ ] Nie ponawiać wysłanego pytania w ciemno; oddzielić login/CAPTCHA,
  limit dostawcy, timeout, zmianę DOM, pustą odpowiedź i niedostępny model.
- [ ] Dodać testy z fake driverem i `httpx.MockTransport`, bez sieci/konta.

### Faza 2 — Telegram i test całości

**2.1 `/ask` — agent; 1–2 h**

- [ ] Rozszerzyć istniejący synchroniczny bot, bez zmiany biblioteki Telegram.
- [ ] Sprawdzić dozwolonego użytkownika i prywatny czat przed wywołaniem usług.
- [ ] Obsłużyć brak pytania, zajętość, timeout i bezpieczne komunikaty błędów.
- [ ] Wykonać Gemini → lokalny LLM poza pętlą pollingu, z ograniczoną kolejką.
- [ ] Wysyłać plain text, dzielić długie odpowiedzi zgodnie z limitem Telegram.
- [ ] Zachować działanie portfolio/watchlist/health i potwierdzeń zmian.

**2.2 End-to-end — operator + agent; około 1 h**

- [ ] Uruchomić testy regresyjne i nowe mockowane ścieżki `/ask`.
- [ ] W prywatnym Telegramie wysłać przykładowe pytanie o PKO BP.
- [ ] Sprawdzić świeżą odpowiedź Gemini i widoczne źródła/daty lub jawny ich brak.
- [ ] Sprawdzić lokalne streszczenie bez nowych faktów i dostarczenie do Telegram.
- [ ] Sprawdzić awarie obu usług, ponowne pytanie i niedozwolonego użytkownika.
- [ ] Zapisać wynik, czasy, wersje i ograniczenia w rejestrze weryfikacji.

### Faza 3 — daily brief (przyszłość)

- Scheduler APScheduler + ta sama ścieżka LLM.
- Minimalny kontekst portfela/watchlisty z kontrolą prywatności.
- Raporty i źródła zapisane w DB; integracja z kontraktami `briefing/`.
- To „Phase 2 / daily brief” w opisie funkcji, a trzecia faza realizacji
  po infrastrukturze i interaktywnym Telegramie.

## Rejestr weryfikacji

| Obszar | Wynik / dowód |
|---|---|
| Stan kodu | 2026-10-12: przegląd `telegram_bot.py`, `briefing/`, zależności i dokumentacji |
| Dokumentacja MVP | 2026-10-12: `git diff --check`, 27 lokalnych linków/kotwic, składnia 11 bloków Bash i skan sekretów — poprawne; testów live nie wykonywano |
| Ollama / model / API | Nie sprawdzono na Pi |
| Chromium / ChromeDriver / Selenium | 2026-10-13, gothampi: hostowa usługa systemd działa na commit `f25ffd3`; timeout 90 s. Log `/ask` z 06:23 UTC: stage `answer`, host Gemini, edytor widoczny, 0 odpowiedzi, 0 popupów, auth false. Inspekcja UI: ukryty anchor ServiceLogin i widoczny przycisk „Sign in”; lokalny detektor rozszerzono o etykiety widocznych przycisków. |
| Gemini Free / źródła / login | 2026-10-13: zwykłe krótkie/dwuzdaniowe odpowiedzi działają; research z profilu `Work` timeoutował, bo strona pokazywała „Sign in”. Nowa obsługa auth nie była jeszcze wdrożona na Pi; po pushu oczekiwany natychmiastowy `AuthenticationError`, bez retry. |
| `/ask` → Gemini → lokalny LLM → Telegram | 2026-10-13, gothampi, `WEB_SEARCH_ENGINE=gemini`: 404 dla `gemini-2.5-flash`; 503/timeout dla `gemini-3.8-flash`; `gemini-3.5-flash-lite` odpowiedział w 13 s, ale bez daty (błędna data 2024). Ollama `bielik-1.5b` timeout 120 s. |
| Gemini API — modele (Free Tier) | 2026-10-13, gothampi, bez Google Search: `3.5-flash-lite` 0,7 s, `3.1-flash-lite` 3,1 s, `3.5-flash` 3,5 s, `3.6-flash` 4,8 s, `flash-lite-latest` 6,3 s, `3-flash-preview` 20 s, `3.8-flash` 39 s; `3.7-flash` i `flash-latest` timeout 45 s; `2.5-*` 404. Z Google Search: 429 na wszystkich. Wybrano `3.6-flash,3.5-flash-lite,3.1-flash-lite` (`3.5-flash` jest wycofany i przekierowuje na `3.6-flash`). |
| Testy usług / regresja | 2026-10-13: pytest bez `test_database_backup.py` (wymaga `fcntl`, Linux) — zaliczone na Windows |
| Limit Gemini — Pacific Time | 2026-10-15, Python 3.12 / SQLite: `python -m pytest -q` — 559 zaliczonych; testy północy PST/PDT, dni DST 23/25 h, kolejnych prób modeli i fail-closed. Bez wywołań live. |

## Następne kroki

1. Decyzja operatora: billing w AI Studio → `GEMINI_API_GOOGLE_SEARCH=true`
   i aktualne wiadomości w `/ask`; bez billing bot zna tylko datę, nie newsy.
2. Test live w Telegramie: `/ask jaki jest dzień?` po wdrożeniu.
3. Zwracać źródła (`groundingMetadata`) w odpowiedzi — po włączeniu wyszukiwania.
4. Wrócić do formatowania lokalnym LLM po doborze szybszego modelu/timeoutu.

## Przekazanie następnej sesji

### Start dla Copilota w GitHub WWW

Zadanie: dodać wspierany adapter Gemini API dla `/ask`, aby usunąć zależność od
logowania Google w Chromium. Zaczynaj od `services/llm/base.py`,
`services/llm/factory.py`, `services/llm/gemini_service.py`,
`services/llm/ollama_service.py`, `telegram_bot.py` i
`tests/test_llm_services.py`.

- Dodaj osobny silnik, np. `gemini_api`, bez zmiany znaczenia istniejącego
  `gemini` (Selenium), i użyj już obecnego `httpx`/`httpx.MockTransport`.
- Klucz nazwij `GEMINI_API_KEY`; dodaj tylko pusty wpis do `.env.example`.
  Nie wklejaj klucza do promptu, kodu, testów, logów ani repozytorium. Operator
  zapisuje go wyłącznie w `.env` na Pi z uprawnieniami `0600`.
- Kandydat do bezpłatnego researchu: `gemini-2.5-flash` z narzędziem
  `google_search`. Według oficjalnego cennika sprawdzonego 2026-10-13 darmowy
  tier obejmuje tokeny oraz do 500 zapytań groundingowych dziennie (limit
  współdzielony z Flash-Lite). Zweryfikuj ceny, region i dostępność ponownie
  podczas implementacji; limity mogą się zmieniać.
- Nie podpinaj billing, nie włączaj Prepay/Postpay ani paid-tier projektu.
  Jeśli Free Tier/grounding wymagałby billing dla tego konta, zatrzymaj zmianę
  i zgłoś blokadę operatorowi.
- Zwracaj cytowania/source URLs z odpowiedzi groundingowej, zachowaj kontrakt
  `WebSearchEngine` i fallback. Ollama ma nadal tylko formatować surowy wynik.
- Dodaj testy `MockTransport`: sukces z cytowaniami, brak klucza, 401/403,
  429, timeout, niepoprawne/puste odpowiedzi. Bez testów live w CI.
- Free Tier może używać promptów do ulepszania produktów Google; nie wysyłaj
  danych portfela ani innych poufnych informacji. Po implementacji sprawdź
  `/ask` na Pi i dokumentuj zużycie/limity bez zapisywania klucza.

Dokumentacja do sprawdzenia przy pracy:
[Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing),
[Google Search grounding](https://ai.google.dev/gemini-api/docs/google-search),
[billing tiers](https://ai.google.dev/gemini-api/docs/billing).
Wszystkie trzy strony sprawdzono 2026-10-13; nie traktuj podanych limitów jako
stałych. Nie deklaruj API ani live `/ask` jako działających przed wdrożeniem i
testem na Pi.
