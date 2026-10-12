# MVP Status

Ostatnia aktualizacja: 2026-10-12.
**Bieżący sprint: implementacja usług; weryfikacja live na Pi pozostaje otwarta.**
Ten plik jest trwałym źródłem stanu projektu, nie automatycznie aktualizowanym
cache. Po każdej sesji zapisujemy tu wynik, dowody, blokery i następny krok.

## Decyzje

- Gemini **Free**, przez Chromium + Selenium na Raspberry Pi z **GUI**.
- Lokalny LLM jest częścią MVP: Ollama + `llama3.1:8b` (Llama 8B).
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

Powyższy stan kodu sprawdzono w repozytorium; nie jest dowodem aktualnego
stanu usług ani odtworzenia backupu na Pi.

## W toku

- Przygotowanie instalacji Ollama przez operatora; brak potwierdzenia instalacji.

## Blokery i niewiadome

- Nie znamy modelu Pi, RAM, wolnego dysku ani rzeczywistej szybkości Llama 8B.
- Na Pi potwierdzono zgodność Chromium 154.0.8037.92 z ChromeDriver
  154.0.8037.92 oraz Selenium 4.51.0. Krótki prompt działa, a odpowiedź
  dwuzdaniowa zajęła 24,6 s. Timeout Gemini wynosi 90 s; dodano retry
  odczytu po rerenderze DOM. Research po 90 s nie tworzy węzła odpowiedzi
  ani wskaźnika generowania; wymaga sprawdzenia stanu strony Gemini.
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
| Chromium / ChromeDriver / Selenium | 2026-10-12, gothampi (Debian 13 arm64): Chromium i ChromeDriver 154.0.8037.92, Selenium 4.51.0 / Python 3.13.5. Usunięto kliknięcie zasłanianego edytora, dodano retry `StaleElementReferenceException`, Gemini timeout 90 s; lokalne `tests/test_llm_services.py`: 38 passed. Na GUI, z `.env` i profilem `Default`, krótkie pytania działają; odpowiedź dwuzdaniowa zajęła 24,6 s. Prompt badawczy po 90 s nadal bez odpowiedzi; DOM: 0 `model-response`, 0 wskaźników generowania, adapter nie wykrył aktywnego linku logowania. Driver: `/home/kubadmin/.local/bin/chromedriver`; ścieżki zapisane lokalnie w `.env`. |
| Gemini Free / źródła / login | 2026-10-12: krótkie odpowiedzi live działają; research timeout po 30 s i po podniesieniu do 90 s, bez węzła odpowiedzi. Źródeł nie zweryfikowano; stan UI dla researchu pozostaje nierozstrzygnięty |
| `/ask` → Gemini → lokalny LLM → Telegram | Zaimplementowane; testowane z fake browserem i MockTransport, live na Pi nie sprawdzono |
| Testy usług / regresja | 2026-10-12: pełny pytest — 491 testów zaliczonych; CLI potwierdza fabryki i trzy strumienie JSON |

## Następne kroki

1. Operator weryfikuje Ollama i zapisuje parametry sprzętu oraz wynik testu.
2. Operator weryfikuje Chromium/Selenium, login i warunki korzystania z Gemini.
3. Agent utrzymuje testy usług i `/ask`; kolejka workerów pozostaje przyszłym zadaniem.
4. Operator wykonuje test end-to-end; dopiero po nim oznaczamy MVP jako działające.

## Przekazanie następnej sesji

Usługi i `/ask` są zaimplementowane w `services/llm/` i `telegram_bot.py`.
Najpierw zweryfikuj setup oraz logowanie na Pi według `LLM_ARCHITECTURE.md`.
Starsze szczegółowe checklisty obejmują też niezrealizowane rozszerzenia (kolejka,
klasyfikacja CAPTCHA); nie traktuj ich jako dowodu ukończenia. Retry błędów
przejściowych web search jest zaimplementowany (`services/error_handling.py`).
Nie deklaruj zainstalowanych usług ani zaliczonego testu live.
