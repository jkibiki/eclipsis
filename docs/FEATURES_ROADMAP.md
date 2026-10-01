# Plan funkcjonalności

> Etapy są propozycją i zależą od wyboru źródeł danych, dostawcy LLM, modelu portfela oraz sprzętu. Żaden etap nie jest deklaracją już istniejącej funkcjonalności.

## Faza 0 — fundament

- Ustalenie walut, strefy czasowej, modelu pozycji/transakcji i identyfikacji instrumentów.
- Wybór źródeł cen/kursów z uwzględnieniem limitów, licencji i kosztu.
- Minimalny modularny backend, PostgreSQL, migracje i konfiguracja sekretów.
- Autoryzacja pojedynczego identyfikatora Telegrama, logowanie bez sekretów.
- Kopia zapasowa i test odtworzenia.

**Gotowość:** wdrożenie uruchamia się po restarcie, a dane przetrwają odtworzenie kontenerów.

## Faza 1 — MVP

- Telegram jako jedyny interfejs; komendy `/portfolio`, `/watchlist`, `/watch`, `/unwatch`.
- Ręczne dodawanie/edycja/usuwanie pozycji oraz ustawień przez propozycję i obowiązkowe potwierdzenie.
- Walidacja instrumentu, ilości, waluty i podstawowe ostrzeżenia ryzyka.
- PostgreSQL jako źródło prawdy, audyt wykonanych zmian i bezpieczne callbacki.
- Jeden skonfigurowany adapter cen oraz widoczne źródło i czas aktualizacji.
- Podstawowe wyceny portfela w walucie instrumentu i bazowej, jeśli dostępny jest kurs.
- Polling Telegrama, Docker Compose, instrukcja Raspberry Pi, healthcheck i kopie.
- LLM do interpretacji dozwolonych intencji tylko za feature flagą; brak LLM nie blokuje komend.

**Gotowość:** pytanie/zmiana obsługiwane poprawnie, każda mutacja zatwierdzana, brak cichego sukcesu przy nieaktualnych danych.

## Faza 2 — asystent kontekstowy

- Naturalny język dla portfela, watchlisty i ustawień z dopytywaniem o brakujące pola.
- Historia konwersacji o kontrolowanej retencji i podsumowany kontekst.
- Analiza ekspozycji, zmian, koncentracji oraz scenariuszy kursowych.
- Harmonogram odświeżania i alerty progowe konfigurowane przez Telegram.
- Zapisywanie raportów/wycen historycznych i widoczność błędów dostawcy.
- Limity kosztów, timeouty, metryki oraz zarządzanie cache.

## Faza 3 — research i automatyzacja

- Opcjonalny adapter researchowy, po sprawdzeniu `@xbtlin/ai-berkshire` (licencja, integracja, prywatność, koszt i rzeczywiste możliwości).
- Raporty jakościowe dla obserwowanych instrumentów, jawnie oddzielone od danych cenowych i wyliczeń.
- Historia transakcji, opłaty, dywidendy i akcje korporacyjne, jeśli model danych oraz źródła to wspierają.
- Import/eksport portfela oraz rozbudowane scenariusze.
- Wersjonowane konfiguracje promptów i testy regresyjne parsera.

## Faza 4 — Pro

- Wiele portfeli lub wielu użytkowników, role i rozdzielenie danych.
- Wiele dostawców, kontrola jakości/uzgadnianie wycen i wymienny provider routing.
- Powiadomienia konfigurowalne, raporty cykliczne i zaawansowane reguły.
- Monitoring, odtwarzanie po awarii, polityki retencji i udokumentowany plan aktualizacji.
- Opcjonalne przyszłe kanały/interfejsy tylko po osobnej decyzji (Telegram pozostaje główny, dopóki nie postanowimy inaczej).

## Poza zakresem bazowym

- Automatyczne składanie zleceń u brokera.
- Automatyczne wykonywanie zmian przez LLM bez zatwierdzenia.
- Założenie, że dowolny publiczny projekt zastępuje profesjonalny/licencjonowany feed rynkowy.
- Dashboard WWW i e-mail — nie są planowane w przyjętym założeniu.

## Kryteria między fazami

Nie przechodź dalej, dopóki poprzedni etap nie ma testów krytycznych ścieżek, walidacji idempotencji potwierdzeń, odtwarzalnych kopii, obsługi nieaktualnych danych oraz dokumentacji konfiguracji. Kolejne funkcje powinny mieć możliwość wyłączenia bez utraty podstawowego dostępu do portfela.

