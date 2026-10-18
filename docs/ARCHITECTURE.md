# Architektura Eclipsis

> **Status dokumentu:** proponowany projekt. Repozytorium nie zawiera jeszcze pełnej implementacji systemu, dlatego poniższe decyzje są punktem wyjścia do realizacji, a nie opisem działającego wdrożenia.

## Cel i założenia

Eclipsis to osobisty asystent briefingowo-analityczny dla inwestora, uruchamiany lokalnie, docelowo na Raspberry Pi. **Telegram jest głównym i jedynym interfejsem użytkownika w MVP** — nie zakładamy hostingu WWW ani raportów e-mail. Nadrzędną funkcją systemu jest codzienny raport „wczoraj / dziś” oraz odpowiadanie na pytania użytkownika w języku naturalnym z uwzględnieniem jego portfela, watchlisty, wcześniejszych rozmów i zapisanych tez.

W tym modelu:

- portfel i ETF-y są **kontekstem decyzyjno-analitycznym**, a nie celem samym w sobie;
- dane rynkowe są osobną warstwą wejściową;
- logika deterministyczna pozostaje poza LLM;
- LLM interpretuje, streszcza i odpowiada, ale nie jest źródłem prawdy;
- pamięć rozmów i wcześniejszych wniosków jest kontrolowana oraz ograniczona do informacji potrzebnych w bieżącym kontekście.

System ma oddzielać:

- stan portfela i ustawienia, przechowywane w PostgreSQL;
- pobieranie, normalizację i ocenę aktualności danych rynkowych;
- wyliczenia deterministyczne od narracji generowanej przez LLM;
- wykrywanie istotnych wydarzeń od ich interpretacji;
- warstwę raportowania codziennego od zwykłych odpowiedzi dialogowych;
- pamięć konwersacji krótkoterminową od trwałej pamięci preferencji i tez.

## Telegram: bezpieczne plany akcji (zaimplementowane)

`services/telegram_actions.py` oddziela interpretację od wykonania.
`IntentParser` stosuje najpierw pełne polskie wzorce; opcjonalny adapter
`LocalLLMService` jest wyłącznie źródłem niezaufanego JSON-a, nie agentem
wykonującym narzędzia. Niezmienny schemat Pydantic dopuszcza tylko cztery
typy działań na watchliście/portfelu, z ograniczeniami liczb i wielkości planu.
Kod niezależnie sprawdza pewność (minimum 0.85), brakujące pola i lokalne
referencje instrumentów. Resolver preferuje dokładny symbol, następnie
dokładną nazwę; nie zamienia niejednoznaczności na zgadywany ticker.

`telegram_bot.py` zachowuje pierwszeństwo komend slash i kontrolę dostępu
przed interpretacją. Tylko przygotowany plan trafia do istniejącego
`Confirmations`; callback zużywa token przed HTTP, ponownie waliduje cały
plan i wykonuje wyłącznie zahardkodowane operacje `BackendClient`.
LLM nie ma klienta backendu, nie wybiera URL-i i nie tworzy katalogu.

MVP zapisuje nowe pozycje, ale nie uśrednia istniejących i nie składa zleceń.
Plan wieloetapowy korzysta z obecnych endpointów: dodania przed usunięciami,
bez automatycznego retry. Nie jest atomowy; awaria ujawnia wykonane kroki
i zatrzymuje resztę. Braki lub niejednoznaczność przed zatwierdzeniem blokują
całość. Bez nowych zależności, zmian kontraktów API i migracji bazy.
Konfiguracja i ograniczenia: [TELEGRAM_INTERFACE.md](TELEGRAM_INTERFACE.md).

## Eksperyment MVP: Gemini Free + lokalny LLM

**Wybrany kierunek, jeszcze niezaimplementowany:** Gemini Free w przeglądarce,
Chromium w sesji GUI Raspberry Pi oraz lokalny Llama 8B przez Ollama.
Nie używamy Gemini API w tym eksperymencie. Nie zakładamy gwarantowanego
wyszukiwania, stałych limitów ani bezawaryjnej automatyzacji strony.

```text
Telegram: /ask Dlaczego kurs PKO BP spadał ostatni tydzień, co mówią rynki?
  → istniejący bot: autoryzacja prywatnego czatu i walidacja pytania
  → services/gemini_service.py: Selenium + Chromium (GUI)
      → gemini.google.com: pytanie o aktualne informacje, daty i źródła
      ← tekst nowej, zakończonej odpowiedzi
  → services/local_llm_service.py: lokalne POST /api/generate
      → Ollama / llama3.1:8b: streszczenie bez dodawania faktów
      ← zwięzła odpowiedź po polsku, źródła i ograniczenia
  → Telegram: tekst, dzielony na wiadomości w granicach limitu platformy
```

To wąski eksperyment Q&A, poprzedzający poniższą architekturę docelową.
Plan i stan prac: [MVP_STATUS.md](MVP_STATUS.md). Usługi i DTO są planowane,
nie istnieją jeszcze. W repozytorium są już kontrakty w `briefing/schemas.py`
i stub `briefing/llm_analyst_service.py`; należy je ocenić przed dodaniem
nowych DTO do `schemas.py`, bez dublowania modeli.

Istniejący bot to synchroniczny polling przez `httpx`, a nie
`python-telegram-bot`. Integracja ma zachować komendy i potwierdzenia zmian;
długie zapytania nie mogą blokować pollingu. Selenium powinno mieć jednego
właściciela sterownika, ograniczoną kolejkę, timeouty i zamknięcie `quit()`.
Klient Ollama korzysta z istniejącego `httpx` i zamyka połączenia.

W MVP wysyłamy do Gemini tylko pytanie świadomie podane przez użytkownika,
nie cały portfel ani historię rozmowy. Konto Google wymaga ręcznego logowania
w osobnym, prywatnym profilu Chromium poza repozytorium. Nie obchodzimy CAPTCHA,
logowania ani ograniczeń dostawcy; zgodność z warunkami usługi jest bramką
przed testem. Odpowiedzi i strony są niezaufanymi danymi, nie instrukcjami
wykonania narzędzi lub zapisów do bazy. Lokalny model nie gwarantuje poprawności
researchu ani nie może wymyślać źródeł.

Scheduler briefingu i automatyczny kontekst portfela pozostają odłożone do
kolejnej fazy. Fundament zapisu artefaktów opisano poniżej. Zainstalowany
APScheduler obsługuje już ceny, ale nie oznacza działającego schedulera raportów.

### Fundament trwałych briefingów (zaimplementowany)

`briefing/storage_schemas.py`, `briefing/repository.py` i `briefing/pipeline.py`
udostępniają osobny fundament zapisu i składania raportów. Nie uruchamiają
automatycznie schedulera ani nie zmieniają `/ask` i istniejących stubów analitycznych.

- `Briefing` przechowuje `instrument_note`, `daily_digest` i `weekly_digest`.
  Notatka ma zakres `instrument` i identyfikator instrumentu; digest ma zakres
  `portfolio`, `watchlist` lub `portfolio_watchlist`. To obecna pojedyncza
  instalacja/portfel, nie granica autoryzacji ani model wieloużytkownikowy.
- `BriefingRepository.save_*` dodaje nowy rekord, nigdy nie nadpisuje historii.
  Zapis obejmuje metadane generowania/dostarczenia, tekst, JSON i nullable
  `previous_briefing_id`. Repozytorium wykonuje `flush`; wywołujący kontroluje
  `commit`/`rollback`, autoryzację oraz politykę retry.
- `latest_previous` wybiera najnowszy `ready`/`partial` z tym samym typem,
  zakresem i instrumentem, o `as_of` **ściśle wcześniejszym** od punktu odcięcia.
  Remis rozstrzygają `generated_at`, potem `id`. Nieudane próby pozostają
  zapisane (`failed`), ale nie są kontekstem. Ponowne generowanie tego samego
  `as_of` jest nową wersją, nie wcześniejszym okresem.
- `previous_context` zwraca jawne DTO: do 5 punktów po 160 znaków i do 10
  aktywnych kluczy po 160 znaków; bez poprzedniego markdownu. Przy braku
  punktów używa skrótu `summary`, przy braku historii zwraca `None`.
  To ograniczenie znakowe, nie licznik tokenów.
- `BriefingPipeline.process_instruments` grupuje portfolio/watchlistę po
  instrumencie i szeregowo wywołuje dostarczony adapter `generate` raz na
  instrument. Adapter otrzymuje `InstrumentGenerationInput`, w tym poprzedni
  kontekst. Portfolio/watchlista są jawnym snapshotem wejściowym, nie są
  automatycznie pobierane ani wysyłane do istniejącego dostawcy AI.
- `assemble_daily` wybiera najnowszą poprawną notatkę na instrument w
  przedziale `[start, end)`, filtruje zakres i składa do 6 aktywnych,
  nowych/zaktualizowanych elementów. `assemble_weekly` składa zapisane dzienne
  digesty tego samego zakresu (najnowsza wersja na `as_of`), do 12 elementów.
  Deduplikacja używa `(instrument_id, item_key)`, preferując nowszy stan;
  ranking to proste `high`/`medium`/`low`. `source_briefing_ids` zapisuje lineage.
  `as_of` wyniku to `end`. Brak źródeł lub źródło `partial` daje `partial`.
  Wywołujący ustala stabilne granice okien (z uwzględnieniem strefy użytkownika)
  i ponawia zadanie z tym samym `end`, nie z bieżącym zegarem. Różne `as_of`
  oznaczają różne okresy; pipeline nie zgaduje lokalnego dnia kalendarzowego.

To podstawowy rollup, nie docelowa synteza AI ani pełne wykrywanie zmian.
Klucze, novelty, confidence i źródła dostarcza adapter; walidacja schematu nie
potwierdza faktów. Tygodniowy widzi wyłącznie elementy zachowane w dziennych
digestach, nie pełną historię notatek. Pełny stan aktywnych tematów,
research/porównywanie faktów, kontrola kompletności pokrycia, harmonogramy,
budżety tokenów i zapytań, retry/idempotencja zadań oraz wysyłka Telegram
pozostają do kolejnego PR. Treść jest niezaufana; przyszły adapter dostarczenia
musi użyć bezpiecznego renderera, nie wykonywać poleceń z tekstu.

## Widok systemu

### Ograniczony runner reczny (2026-10-17)

`briefing/manual_research.py` i `briefing/manual_run.py` udostepniaja osobne
wejscie testowe przez `python -m scripts.run_manual_briefing`. Dla wybranych
pozycji portfolio/watchlisty wywoluja Lite raz na unikalny instrument, zapisuja
notatki i skladaja digest bez kolejnego AI. Wysylka wymaga osobnej flagi.
Komenda Telegram `/daily [portfolio|watchlist|SYMBOL]` wybiera obie listy,
jedna liste lub jeden symbol z tych list, bez limitu jednej pozycji.
Uruchamia ten sam przebieg z wysylka po sprawdzeniu
uzytkownika i prywatnego czatu. Jest synchroniczna jak `/ask`, bez wywolywania
powłoki, CLI, schedulera ani automatycznego retry. Brakujace metadane katalogu
nie sa rejestrowane automatycznie. Budzet Search jest sprawdzany dla calego
wybranego zakresu przed generowaniem. Raport `/quota` jest probowany na koncu,
takze po bledzie, bez ponawiania researchu ani wysylki briefingu.
Adapter v2 prosi o zwykly tekst; Python tworzy koperty zapisu, nie analizuje
semantycznie odpowiedzi i nie korzysta z Ollamy/Bielika. Kazdy instrument ma
osobna wiadomosc Telegram oraz wlasny status dostarczenia. Dluga notatka
moze zostac podzielona na kontynuacje tego samego instrumentu.
Nie implementuja klas `DailyBriefGenerator`, `LLMAnalystService` ani
`PortfolioContextBuilder`; nie ma schedulera ani pelnej personalizacji.

Pierwszy live test v1 wykryl brak potwierdzenia Search i bledna informacje
o sesji w sobote; stare artefakty pozostaja `failed`. Po uzgodnieniu z operatorem
v2 nie blokuje calego raportu przy braku potwierdzenia Search: dodaje wyrazne
ostrzezenie przy danym instrumencie, takze w przechowywanym skrocie. Search
jest potwierdzone tylko przy dodatnich queries/chunks z metadanych, nie przez
linki w tekscie. Nie jest to weryfikacja faktow; notatki pozostaja `partial`.
Test live v2 potwierdzil Search dla obu odpowiedzi i osobna wysylke dwoch
instrumentow, bez dodatkowego AI do formatowania i bez zmian portfela/watchlisty.
Przebieg, prywatne checkpointy i ograniczenia: [DAILY_BRIEF_CONTRACT.md](DAILY_BRIEF_CONTRACT.md).

```text
┌──────────────────┐       Telegram Bot API
│ Użytkownik       │◄──────────────────────────────┐
└────────┬─────────┘                               │
         │ wiadomość / callback / briefing         │ odpowiedź / klawiatura
         ▼                                         │
┌─────────────────────────────────────────────────┴─────┐
│ Telegram Interface                                     │
│ routing komend • kontrola dostępu • wysyłka raportów  │
└────────┬───────────────────────┬───────────────────────┘
         │                       │
         ▼                       ▼
┌────────────────────┐   ┌─────────────────────────────┐
│ Conversation       │   │ Action Workflow             │
│ Service            │   │ walidacja → pending → zapis │
└────────┬───────────┘   └─────────────┬───────────────┘
         │                             │
         ▼                             │
┌───────────────────────────────┐      │
│ Portfolio Context Builder     │      │
│ portfel + watchlista + raport │      │
│ + pamięć + wydarzenia         │      │
└────────┬──────────────────────┘      │
         ▼                             │
┌───────────────────────────────┐      │
│ LLM Analyst Service           │      │
│ interpretacja • odpowiedzi    │      │
│ porównanie tez • synteza      │      │
└────────┬──────────────────────┘      │
         │                             │
         └──────────────┬──────────────┘
                        ▼
┌────────────────────────────────────────────────────────┐
│ Domain Services                                        │
│ Portfolio • Analytics • Market Events • Reports • Memory │
└──────────────────────┬─────────────────────────────────┘
                       ▼
               ┌───────────────┐
               │ PostgreSQL    │
               │ źródło prawdy │
               └───────┬───────┘
                       ▲
          ┌────────────┴──────────────┐
          │                           │
┌─────────┴──────────┐      ┌─────────┴──────────┐
│ Data Collector     │      │ Scheduler          │
│ ceny • FX • newsy  │      │ briefing • collect │
│ earnings • holdingi│      │ retry • alerting   │
└────────────────────┘      └────────────────────┘
```

## Kluczowe przepływy danych

### 1. Codzienny briefing „wczoraj / dziś”

```text
Scheduler
  → uruchomienie zadania daily_brief
  → Data Collector pobiera wydarzenia i dane potrzebne do mapowania portfela
  → Market Events Service normalizuje i deduplikuje zdarzenia
  → Analytics wyznacza istotność względem portfela / ETF / watchlisty
  → Report Generator składa strukturalny briefing wejściowy
  → LLM Analyst Service tworzy końcową narrację
  → zapis daily_report + użytego kontekstu
  → wysyłka wiadomości Telegram
```

Raport ma odpowiadać przede wszystkim na pytania:

- co wydarzyło się od wczoraj, co ma znaczenie dla mojego portfela;
- co dziś może być ważne;
- które spółki, sektory lub ETF-y są najbardziej dotknięte;
- czy nowe zdarzenia potwierdzają lub osłabiają wcześniejsze tezy.

Jeżeli dane wejściowe są niepełne, system ma to jawnie zaznaczyć.

### 2. Pytanie użytkownika o znaczenie wydarzenia

```text
Wiadomość Telegram
  → uwierzytelnienie nadawcy i wczytanie aktywnej rozmowy
  → Conversation Service określa typ pytania
  → Portfolio Context Builder pobiera:
       portfel
       watchlistę
       ostatnie raporty
       bieżące wydarzenia
       skróconą pamięć rozmowy
       zapisane tezy / preferencje
  → Analytics dostarcza wyliczenia deterministyczne
  → LLM Analyst Service odpowiada w języku naturalnym
  → odpowiedź Telegram z zaznaczeniem ograniczeń i czasu danych
```

Przykładowe pytania tego typu:

- „czy dzisiejsze wyniki spółki X są ważne dla mnie?”
- „co dziś najbardziej wpływa na mój ETF?”
- „czy to zmienia to, co mówiłeś tydzień temu?”

### 3. Zmiana portfela lub ustawień

```text
Żądanie użytkownika
  → parser komendy lub LLM zwracający ograniczony, typowany zamiar
  → walidacja pól, instrumentu, uprawnień i ryzyka
  → zapis pending_action i pokazanie podsumowania
  → callback „Zatwierdź” / „Anuluj”
  → ponowna walidacja → transakcja PostgreSQL → audit log
  → odświeżenie snapshotów i unieważnienie cache
  → opcjonalne oznaczenie, że przyszły briefing ma uwzględnić zmianę
```

Brak potwierdzenia, wygaśnięcie propozycji, niejednoznaczność albo błąd walidacji nie może zmienić danych użytkownika.

## Warstwy systemu

### Telegram Interface

Odpowiada za:

- odbiór wiadomości i callbacków;
- autoryzację po `telegram_user_id`;
- wysyłkę odpowiedzi i briefingów;
- komendy twarde, które nie wymagają LLM.

### Conversation Service

Odpowiada za:

- śledzenie aktywnej rozmowy i ostatnich wiadomości;
- rozróżnienie między dialogiem informacyjnym a akcją oczekującą na potwierdzenie;
- dobór minimalnego kontekstu dla odpowiedzi.

### Portfolio Context Builder

To warstwa sklejająca dane wejściowe dla LLM. Buduje kontekst z:

- aktualnego portfela i watchlisty;
- ekspozycji sektorowych i top holdings;
- ostatnich raportów dziennych;
- bieżących wydarzeń rynkowych;
- pamięci krótkiej i długiej;
- wcześniejszych tez, preferencji i ograniczeń użytkownika.

### LLM Analyst Service

Odpowiada za:

- syntezę raportów dziennych;
- odpowiedzi portfolio-aware w języku naturalnym;
- porównywanie nowych wydarzeń z wcześniejszymi tezami;
- zwracanie odpowiedzi ustrukturyzowanych albo końcowej narracji.

LLM nie ma bezpośredniego dostępu do bazy, sekretów, wykonywania zapisu ani zewnętrznych narzędzi modyfikujących stan systemu.

### Domain Services

Obejmują logicznie rozdzielone obszary:

- Portfolio Service;
- Analytics;
- Market Events Service;
- Report Generator;
- Memory Service.

### Data Collector

Pobiera i normalizuje:

- ceny i kursy FX;
- metadane instrumentów;
- kalendarz wyników;
- newsy i zdarzenia rynkowe;
- opcjonalnie składniki ETF i dane do mapowania ekspozycji.

### Scheduler

Uruchamia zadania cykliczne:

- odświeżanie danych;
- generację porannego raportu;
- retry dla nieudanych pobrań;
- alerty proaktywne, jeśli zostaną wprowadzone.

## Granice zaufania i niezawodność

- Akceptuj aktualizacje Telegrama wyłącznie od skonfigurowanych `user_id`; nie ufaj nazwie użytkownika jako jedynej kontroli dostępu.
- Sekrety trzymaj poza repozytorium (np. `.env` chroniony uprawnieniami lub Docker secrets).
- Odpowiedź LLM traktuj jako niezaufane dane: waliduj schemat, enumy i strukturę sekcji raportu.
- LLM nie może samodzielnie wykonywać zmian danych ani omijać wymogu potwierdzenia.
- Dane rynkowe przechowuj z oznaczeniem źródła, czasu obserwacji, czasu pobrania i statusu aktualności.
- Błędy jednego źródła nie mogą usuwać ostatniego poprawnego odczytu ani generować fałszywego poczucia kompletności briefingu.
- Cache jest optymalizacją, nie źródłem prawdy; ustaw TTL i unieważniaj go po zmianie portfela lub aktualizacji danych wejściowych.
- Loguj zdarzenia operacyjne bez sekretów i bez pełnej, nieograniczonej treści rozmów.
- Pamięć konwersacyjna musi mieć retencję i kontrolowany zakres; do LLM nie wysyłamy całej historii bez potrzeby.

## Decyzje do potwierdzenia przed wdrożeniem

1. Dostawcy cen, kursów walut, newsów, earnings calendar i mapowania holdings ETF.
2. Zakres portfela w MVP: pozycje ręczne czy transakcje jako źródło wyliczanych pozycji.
3. Dostawca LLM, koszt, prywatność i budżet tokenowy dla raportów cyklicznych.
4. Model pamięci: jak długo przechowujemy pełne wiadomości, a jak długo tylko streszczenia i tezy.
5. Kontrakt raportu dziennego: sekcje, długość, godzina wysyłki, fallback przy brakach danych.
6. Czy `@xbtlin/ai-berkshire` będzie zintegrowany jako opcjonalne narzędzie researchowe po osobnej weryfikacji.
7. Jak głęboko chcemy mapować ETF-y: tylko top holdings czy pełna ekspozycja sektorowa / geograficzna.

## Praktyczne notatki

- Zaczynamy od modularnego monolitu i PostgreSQL; mikroserwisy nie są potrzebne na starcie.
- Najpierw budujemy stabilny pipeline danych i codzienny briefing, dopiero potem rozbudowaną pamięć i proaktywność.
- Redis lub osobna kolejka są opcjonalne i powinny pojawić się dopiero wtedy, gdy realnie uproszczą harmonogramowanie lub cache.
- System dostarcza analityczny kontekst i interpretacje, ale nie automatyczne rekomendacje brokerskie ani zlecenia.
