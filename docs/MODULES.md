# Moduły Eclipsis

> **Status:** proponowany podział odpowiedzialności dla planowanego systemu; nie oznacza, że moduły są już zaimplementowane.

## 1. Portfolio Service

**Odpowiedzialność:** ewidencja instrumentów, pozycji/zdarzeń portfelowych i obserwowanych walorów.

- Obsługuje dodawanie, zmianę i usuwanie pozycji oraz watchlisty.
- Stosuje walidację domenową: wymagane pola, dodatnia ilość, obsługiwana waluta, poprawny symbol.
- Zapisuje każdą zaakceptowaną zmianę w transakcji i historii audytowej.
- Udostępnia Analytics jednolity odczyt portfela.
- Rekomendacja modelu danych: transakcje kupna/sprzedaży jako rejestr zdarzeń; pozycje wyliczane z transakcji. Jeżeli MVP przyjmie prostsze pozycje ręczne, decyzję i ograniczenia trzeba jawnie opisać.

**Nie robi:** nie pobiera cen i nie pozwala LLM-owi zapisywać bezpośrednio do bazy.

## 2. Data Collector

**Odpowiedzialność:** pobieranie i normalizacja metadanych instrumentów, cen, kursów walut oraz opcjonalnych wiadomości.

- Używa adapterów dostawców, aby możliwa była ich wymiana.
- Przechowuje źródło, walutę, czas obserwacji i czas pobrania.
- Waliduje format, wartości niemożliwe, braki oraz limity dostawcy.
- Oznacza dane nieaktualne i raportuje błędy bez usuwania ostatniej poprawnej próbki.

**Research:** `@xbtlin/ai-berkshire` może być rozważany jako opcjonalne narzędzie do researchu/analizy. Przed integracją należy sprawdzić aktualny interfejs, licencję, wymagania i możliwość automatyzacji. Nie traktować go jako feedu cen ani gwarantowanego dostawcy danych rynkowych bez potwierdzenia tych właściwości.

## 3. Analytics

**Odpowiedzialność:** deterministyczne wyliczenia na danych portfela i wycen.

- Wartość pozycji i portfela, zmiany, udziały i ekspozycje.
- Przeliczanie do waluty bazowej z wyraźnym oznaczeniem kursu i czasu.
- Scenariusze typu „co jeśli kurs EUR wynosi X?” jako szacunki zależne od aktualności danych.
- Używa `NUMERIC`/Decimal, nie zmiennoprzecinkowych typów binarnych dla kwot.

**Nie robi:** nie generuje rekomendacji inwestycyjnych i nie ukrywa brakujących wycen.

## 4. Report Generator

**Odpowiedzialność:** składanie wyników Analytics i danych rynkowych w krótkie wiadomości Telegrama.

- Tworzy podsumowanie portfela, watchlisty, alerty i odpowiedzi na pytania.
- Dzieli długie treści z uwzględnieniem limitu Telegrama oraz czytelnie formatuje kwoty.
- Dołącza czas wyceny, walutę i źródło; sygnalizuje braki.
- Nie wykonuje obliczeń finansowych ani zmian danych.

## 5. LLM Service

**Odpowiedzialność:** język naturalny → intencja i ustrukturyzowana propozycja; opcjonalnie synteza odpowiedzi.

- Parsuje dozwolone typy zamiarów, np. `portfolio.add`, `portfolio.remove`, `watch.add`, `settings.set_alert` i `settings.set_currency`.
- Zwraca walidowany JSON z brakującymi polami lub pytaniem doprecyzowującym, nie dowolną komendę do wykonania.
- Proponuje użytkownikowi dokładne podsumowanie. Każda modyfikacja czeka na osobne potwierdzenie.
- LLM nie ma dostępu do bazy, sekretów dostawców danych ani wykonania operacji.
- Obsługuje timeout, błędną odpowiedź, ograniczenie kosztów i fallback do wyjaśnienia / komendy jawnej.

Przykładowy kontrakt zamiaru:

```json
{
  "intent": "portfolio.add",
  "symbol": "VWCE",
  "quantity": "10",
  "unit_price": "108.00",
  "currency": "EUR",
  "missing_fields": [],
  "confidence": 0.94
}
```

Wartości pieniężne są tekstem dziesiętnym w kontrakcie i walidowane po stronie aplikacji. `confidence` nie zastępuje potwierdzenia ani reguł bezpieczeństwa.

## 6. Scheduler

**Odpowiedzialność:** okresowe odświeżanie wycen, generowanie zaplanowanych podsumowań i kontrolowane ponawianie zadań.

- Utrzymuje harmonogram i status zadań; rozróżnia sukces, pominięcie i błąd.
- Zapobiega nakładającym się uruchomieniom i zapisuje czas ostatniego przebiegu.
- Dopuszcza konfigurowalną strefę czasową, okno ciszy i częstotliwość.
- Wysyła powiadomienia wyłącznie do autoryzowanego użytkownika.

## 7. Conversation Service

**Odpowiedzialność:** kontekst i historia rozmów Telegrama.

- Łączy wiadomości przychodzące i odpowiedzi z użytkownikiem/rozmową.
- Udostępnia LLM tylko niezbędny, ograniczony kontekst; nie wysyła całej historii bez potrzeby.
- Odróżnia rozmowę informacyjną od oczekującej akcji i jej callbacku.
- Stosuje retencję i nie zapisuje sekretów ani niepotrzebnych danych osobowych.

## Współpraca modułów

```text
Telegram Interface → Conversation Service → LLM Service (intencja)
        │                                      │
        └──────── komendy / zamiar ────────────┘
                              ↓
                 Portfolio Service (walidacja)
                              ↓
              pending action → potwierdzenie
                              ↓
             Portfolio Service → PostgreSQL
                              ↓
       Data Collector → Analytics → Report Generator
                    Scheduler ────────┘
```

## Zasady integracji

- Moduły domenowe zależą od interfejsów, nie od konkretnego API Telegrama/LLM/dostawcy cen.
- Wymiana stanu w PostgreSQL jest transakcyjna; operacja potwierdzenia jest idempotentna.
- Błędy zewnętrzne mają jawny status i nie są przedstawiane jako poprawne dane.
- Zaczynamy od modularnego monolitu. Mikroserwisy i osobna kolejka nie są wymagane dla instalacji jednego użytkownika.

