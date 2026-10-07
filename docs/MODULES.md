# Moduły Eclipsis

> **Status:** proponowany podział odpowiedzialności dla planowanego systemu; nie oznacza, że moduły są już zaimplementowane.

## Cel podziału

Nadrzędnym przepływem jest codzienny briefing Telegram „wczoraj / dziś”, następnie portfolio-aware Q&A i porównywanie wcześniejszych tez. Portfel jest kontekstem analitycznym, nie produktem księgowym. Poniższe moduły pozostają częścią modularnego monolitu.

## 1. Portfolio Service — źródło kontekstu

**Odpowiedzialność:** ewidencja instrumentów, pozycji/zdarzeń portfelowych i obserwowanych walorów.

- Obsługuje dodawanie, zmianę i usuwanie pozycji oraz watchlisty.
- Stosuje walidację domenową: wymagane pola, dodatnia ilość, obsługiwana waluta, poprawny symbol.
- Zapisuje każdą zaakceptowaną zmianę w transakcji i historii audytowej.
- Udostępnia Analytics i Context Builderowi jednolity, tylko odczytywany stan portfela.
- MVP może korzystać z istniejących pozycji ręcznych; snapshot jest pochodną stanu, nie osobnym źródłem prawdy. Transakcje pozostają obsługiwane, ale rozwój księgowości, dywidend i opłat nie jest priorytetem briefingu.

**Nie robi:** nie pobiera cen i nie pozwala LLM-owi zapisywać bezpośrednio do bazy.

## 2. Data Collector

**Odpowiedzialność:** pobieranie i normalizacja metadanych instrumentów, cen, FX, kalendarza wyników, newsów oraz składu ETF-ów.

- Używa adapterów dostawców, aby możliwa była ich wymiana.
- Przechowuje źródło, walutę, czas obserwacji i czas pobrania.
- Waliduje format, wartości niemożliwe, braki oraz limity dostawcy.
- Oznacza dane nieaktualne i raportuje błędy bez usuwania ostatniej poprawnej próbki.
- Rozróżnia czas zdarzenia/publikacji, czas obserwacji składu ETF i czas pobrania. Nie dopisuje brakujących danych z wiedzy LLM.

**Research:** `@xbtlin/ai-berkshire` może być rozważany jako opcjonalne narzędzie do researchu/analizy. Przed integracją należy sprawdzić aktualny interfejs, licencję, wymagania i możliwość automatyzacji. Nie traktować go jako feedu cen ani gwarantowanego dostawcy danych rynkowych bez potwierdzenia tych właściwości.

## 3. Analytics

**Odpowiedzialność:** deterministyczne wyliczenia na danych portfela i wycen.

- Wartość pozycji i portfela, zmiany, udziały i ekspozycje.
- Przeliczanie do waluty bazowej z wyraźnym oznaczeniem kursu i czasu.
- Scenariusze typu „co jeśli kurs EUR wynosi X?” jako szacunki zależne od aktualności danych.
- Używa `NUMERIC`/Decimal, nie zmiennoprzecinkowych typów binarnych dla kwot.
- Mapuje ekspozycje bezpośrednie i pośrednie przez ETF; nie utożsamia udziału spółki w ETF z jej udziałem w całym portfelu.
- Wyznacza deterministycznie ranking istotności zdarzeń według ekspozycji, typu wydarzenia i watchlisty; wynik zawiera uzasadnienie i wersję reguł.

**Nie robi:** nie generuje rekomendacji inwestycyjnych i nie ukrywa brakujących wycen.

## 4. Market Events — wydarzenia i powiązania

**Odpowiedzialność:** normalizacja i deduplikacja wydarzeń „wczoraj / dziś”.

- Przechowuje fakty ze źródłami, czasami oraz statusem: zaplanowane, opublikowane lub odwołane.
- Łączy zdarzenia z instrumentami, sektorami i krajami; Analytics wylicza ich znaczenie dla konkretnego snapshotu portfela.
- Oddziela znany wynik od oczekiwania i oznacza niepełne pokrycie źródeł.

**Nie robi:** nie interpretuje wpływu narracyjnie i nie uznaje braku wydarzeń za dowód spokojnego rynku.

## 5. Portfolio Context Builder (`portfolio_context_builder`)

**Odpowiedzialność:** budowa minimalnego wejścia LLM z już przygotowanych danych.

- Łączy snapshot portfela/ETF, watchlistę, istotne wydarzenia, ostatnie raporty, pamięć i tezy.
- Dobiera zakres do trybu: daily brief, Q&A lub porównanie tez, zgodnie z [LLM_CONTEXT.md](LLM_CONTEXT.md).
- Stosuje zakres użytkownika/rozmowy, wyklucza wygasłą pamięć i pilnuje budżetu kontekstu.
- Zachowuje źródła, daty, ostrzeżenia o brakach i oddzielenie faktów od interpretacji.

**Nie robi:** nie pobiera samodzielnie newsów, nie liczy ekspozycji przy pomocy LLM i nie zapisuje portfela.

## 6. Report Generator (`daily_brief_generator`)

**Odpowiedzialność:** orkiestracja briefingu na podstawie gotowego kontekstu i deterministycznego rankingu.

- Składa sekcje „wczoraj / dziś”, wpływ na ETF/portfel oraz odniesienia do wcześniejszych tez.
- Zleca narrację LLM Analyst Service, waliduje wynik i przygotowuje deterministyczny fallback.
- Zwraca treść i metadane zgodne z [DAILY_BRIEF_CONTRACT.md](DAILY_BRIEF_CONTRACT.md); adapter Telegram odpowiada za wysyłkę.
- Nie wykonuje obliczeń finansowych, zapisów portfela ani samodzielnego planowania zadań.

## 7. LLM Analyst Service (`llm_analyst_service`)

**Odpowiedzialność:** synteza briefingu, odpowiedzi portfolio-aware i porównanie nowych danych z wcześniejszymi tezami.

- Dostaje wyłącznie typowany, ograniczony kontekst; zwraca sekcje, identyfikatory źródłowych zdarzeń, porównania tez i zastrzeżenia.
- Oddziela fakty od możliwych skutków. Nie wymyśla wyników, składu ETF ani historycznych rekomendacji.
- Zwraca walidowaną strukturę, nie dowolną komendę do wykonania; interpretacja nie jest automatyczną decyzją inwestycyjną.
- LLM nie ma dostępu do bazy, sekretów dostawców danych ani wykonania operacji.
- Obsługuje timeout, błędną odpowiedź, ograniczenie kosztów i fallback do wyjaśnienia / komendy jawnej.

Ewentualny parser zamiarów zmiany danych jest oddzielną ścieżką Action Workflow: ograniczony schemat → walidacja → `pending_action` → potwierdzenie użytkownika → zapis przez Portfolio Service. Narracja analityczna ani ocena pewności modelu nie zastępuje tego przepływu.

## 8. Scheduler

**Odpowiedzialność:** uruchamianie porannego briefingu, odświeżanie danych i kontrolowane ponawianie zadań.

- Utrzymuje harmonogram i status zadań; rozróżnia sukces, pominięcie i błąd.
- Zapobiega nakładającym się uruchomieniom i zapisuje czas ostatniego przebiegu.
- Dopuszcza konfigurowalną strefę czasową, okno ciszy i częstotliwość.
- Wysyła powiadomienia wyłącznie do autoryzowanego użytkownika.
- Rozróżnia wygenerowanie i dostarczenie raportu; retry wysyłki używa zapisanego raportu, nie kolejnej narracji.

## 9. Conversation Service

**Odpowiedzialność:** kontekst i historia rozmów Telegrama.

- Łączy wiadomości przychodzące i odpowiedzi z użytkownikiem/rozmową.
- Udostępnia LLM tylko niezbędny, ograniczony kontekst; nie wysyła całej historii bez potrzeby.
- Odróżnia rozmowę informacyjną od oczekującej akcji i jej callbacku.
- Stosuje retencję i nie zapisuje sekretów ani niepotrzebnych danych osobowych.

## 10. Memory Service (`conversation_memory_manager`)

**Odpowiedzialność:** kontrolowany odczyt i zapis pamięci rozmów oraz tez roboczych.

- Pamięć krótkoterminowa to ograniczone ostatnie wiadomości i streszczenie w zakresie użytkownik/rozmowa.
- Pamięć długoterminowa to wybrane ustalenia i tezy z datą, źródłem, terminem retencji oraz statusem, nie pełny archiwalny czat.
- Teza/rekomendacja robocza jest interpretacją; zapisuje autora, podstawę, poprzednią wersję i warunki ponownej oceny.
- Propozycje LLM zatwierdza polityka aplikacji; preferencje jawnie zmienia użytkownik, model nie aktualizuje ich sam.
- Obsługuje wygaśnięcie i żądanie usunięcia, również w podsumowaniach i kopiach użytego kontekstu.

**Nie robi:** nie promuje automatycznie każdej odpowiedzi do trwałej tezy i nie przekazuje pamięci między nieautoryzowanymi zakresami.

## Współpraca modułów

```text
Scheduler → Data Collector → Market Events → Analytics (istotność/ekspozycje)
                                                   ↓
Portfolio Service + Memory Service → Portfolio Context Builder
                                                   ↓
                    Report Generator → LLM Analyst Service
                             ↓
                walidacja / fallback → raport → Telegram

Telegram → Conversation Service → Context Builder → LLM Analyst → odpowiedź
Telegram → Action Workflow → potwierdzenie → Portfolio Service → PostgreSQL
```

## Zasady integracji

- Moduły domenowe zależą od interfejsów, nie od konkretnego API Telegrama/LLM/dostawcy cen.
- Wymiana stanu w PostgreSQL jest transakcyjna; operacja potwierdzenia jest idempotentna.
- Błędy zewnętrzne mają jawny status i nie są przedstawiane jako poprawne dane.
- Zaczynamy od modularnego monolitu. Mikroserwisy i osobna kolejka nie są wymagane dla instalacji jednego użytkownika.
- Szkielet w pakiecie `briefing/` zawiera tylko DTO i niewdrożone kontrakty czterech serwisów. Nie jest podłączony do API, bota, bazy ani schedulera; metody zgłaszają `NotImplementedError`.
- W przyszłej implementacji walidacja DTO nie zastępuje autoryzacji, kontroli retencji, budżetu tokenów ani weryfikacji źródeł.
