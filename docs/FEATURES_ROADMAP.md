# Plan funkcjonalności

> Etapy są propozycją i zależą od wyboru źródeł danych, dostawcy LLM, modelu portfela oraz sprzętu. Żaden etap nie jest deklaracją już istniejącej funkcjonalności.

## Priorytet nadrzędny

Eclipsis rozwijamy przede wszystkim jako **osobistego asystenta briefingowo-analitycznego na Telegramie**, a nie jako rozbudowany system ewidencji portfela. Portfel, ETF-y, watchlista i historia rozmów są kontekstem do interpretacji wydarzeń rynkowych i odpowiadania na pytania użytkownika.

Najważniejszy rezultat produktu w MVP+ to:

- codzienny raport Telegram „wczoraj / dziś” z uwzględnieniem portfela i watchlisty;
- możliwość zadawania pytań w języku naturalnym;
- odpowiedzi uwzględniające skład portfela, wcześniejsze rozmowy i zapisane tezy/rekomendacje;
- wyraźne oddzielenie danych źródłowych, logiki deterministycznej i warstwy interpretacyjnej LLM.

## Eksperyment Gemini Free + lokalny LLM

Ten eksperyment jest bieżącym priorytetem przed szerszymi fazami poniżej.
Wybór: **Gemini Free przez Selenium/Chromium w GUI Pi + Ollama/Llama 8B**.
Nie jest to integracja API Gemini ani wdrożona funkcjonalność.

| Funkcja | Wejście → wynik | Stan / zależność |
|---|---|---|
| Research w Gemini | Pytanie o rynek → surowy tekst z datami i źródełami, jeśli Gemini je zwróci | Planowane; wymaga weryfikacji Chromium, Selenium, konta i warunków usługi |
| Formatowanie lokalnym LLM | Tekst Gemini → krótka analiza po polsku z zachowaniem źródeł i zastrzeżeń | Planowane; wymaga Ollama i modelu Llama 8B |
| Telegram Q&A | `/ask <pytanie>` → Gemini → lokalny LLM → odpowiedź | Planowane; zależy od obu usług |
| Daily brief | Harmonogram → ta sama ścieżka analizy → raport | Przyszła faza; poza pierwszym eksperymentem |

Plan, właściciele, estymaty i aktualizowany stan:
[MVP_STATUS.md](MVP_STATUS.md). Instrukcja kontynuowania prac:
[AGENTS.md](AGENTS.md). Swobodne wiadomości bez `/ask` można dodać po
sprawdzeniu routingu komend; na start jawna komenda ogranicza przypadkowe
wysyłanie danych do zewnętrznego dostawcy.

## Faza 0 — fundament

- Ustalenie walut, strefy czasowej, modelu pozycji/transakcji i identyfikacji instrumentów.
- Wybór źródeł cen/kursów z uwzględnieniem limitów, licencji i kosztu.
- Minimalny modularny backend, PostgreSQL, migracje i konfiguracja sekretów.
- Autoryzacja pojedynczego identyfikatora Telegrama, logowanie bez sekretów.
- Kopia zapasowa i test odtworzenia.

**Gotowość:** wdrożenie uruchamia się po restarcie, a dane przetrwają odtworzenie kontenerów.

## Faza 1 — MVP operacyjne

- Telegram jako jedyny interfejs; komendy `/portfolio`, `/watchlist`, `/watch`, `/unwatch`.
- Ręczne dodawanie/edycja/usuwanie pozycji oraz ustawień przez propozycję i obowiązkowe potwierdzenie.
- Walidacja instrumentu, ilości, waluty i podstawowe ostrzeżenia ryzyka.
- PostgreSQL jako źródło prawdy, audyt wykonanych zmian i bezpieczne callbacki.
- Jeden skonfigurowany adapter cen oraz widoczne źródło i czas aktualizacji.
- Podstawowe wyceny portfela w walucie instrumentu i bazowej, jeśli dostępny jest kurs.
- Polling Telegrama, Docker Compose, instrukcja Raspberry Pi, healthcheck i kopie.
- LLM do interpretacji dozwolonych intencji tylko za feature flagą; brak LLM nie blokuje komend.

**Gotowość:** pytanie/zmiana obsługiwane poprawnie, każda mutacja zatwierdzana, brak cichego sukcesu przy nieaktualnych danych.

## Faza 2 — daily briefing MVP

- Scheduler uruchamia codzienny raport o stałej porze według strefy czasowej użytkownika.
- Raport obejmuje dwa horyzonty: **co wydarzyło się wczoraj** oraz **co może być ważne dziś**.
- Źródła danych obejmują co najmniej: kalendarz wyników, najważniejsze newsy rynkowe oraz dane potrzebne do mapowania wydarzeń na portfel lub watchlistę.
- System wyznacza istotność zdarzeń względem portfela: top holdings, sektory, regiony, instrumenty obserwowane.
- Generator raportu tworzy krótką wiadomość Telegram z sekcjami: najważniejsze wydarzenia, wpływ na portfel, co obserwować dziś.
- Każdy raport zapisuje użyte dane wejściowe, czas wygenerowania i wynik końcowy do późniejszego odwołania w rozmowie.
- Jeżeli danych brakuje lub są nieaktualne, raport mówi o tym wprost zamiast tworzyć pozornie pełny briefing.

**Gotowość:** użytkownik codziennie dostaje użyteczny raport powiązany z jego portfelem, a system potrafi odtworzyć, z czego raport powstał.

## Faza 3 — kontekstowe Q&A

- Pytania w języku naturalnym dotyczące wydarzeń, spółek, ETF-ów, ekspozycji i wcześniejszych raportów.
- `portfolio_context_builder` składa kontekst z: portfela, watchlisty, ostatnich raportów, bieżących wydarzeń i krótkiej historii rozmowy.
- LLM odpowiada z uwzględnieniem priorytetu użytkownika: wpływ na portfel i ETF-y, nie ogólna analiza rynku bez kontekstu.
- Routing rozdziela pytania czysto informacyjne od komend zmieniających dane.
- Odpowiedzi zawierają jawne rozróżnienie między faktem źródłowym, wyliczeniem deterministycznym i interpretacją modelu.
- Dodany zostaje fallback: gdy kontekst jest niewystarczający lub dane są zbyt stare, system odpowiada ograniczeniami zamiast konfabulować.

**Gotowość:** użytkownik może dopytać o znaczenie wydarzenia „dla mnie”, a odpowiedź uwzględnia realny skład portfela i bieżący briefing.

## Faza 4 — pamięć i śledzenie tez

- `conversation_memory_manager` utrzymuje krótkoterminową historię rozmowy i długoterminowe fakty o preferencjach użytkownika.
- System zapisuje trwałe preferencje, np. styl raportu, interesujące klasy informacji, godziny raportów i wykluczenia tematów.
- Powstaje rejestr wcześniejszych tez i rekomendacji roboczych, aby dało się odpowiadać: „czy coś zmieniło się względem zeszłego tygodnia?”.
- Raport dzienny może wskazywać, czy nowe wydarzenia potwierdzają, osłabiają albo zmieniają wcześniejszą interpretację.
- Retencja i zakres pamięci są kontrolowane; do LLM trafia tylko streszczenie istotne dla bieżącego pytania lub raportu.

**Gotowość:** rozmowa ma ciągłość, a system pamięta ustalenia i potrafi porównywać nowe wydarzenia z wcześniejszymi wnioskami.

## Faza 5 — research i automatyzacja wspierająca

- Opcjonalny adapter researchowy, po sprawdzeniu `@xbtlin/ai-berkshire` (licencja, integracja, prywatność, koszt i rzeczywiste możliwości).
- Raporty jakościowe dla obserwowanych instrumentów, jawnie oddzielone od danych cenowych i wyliczeń.
- Wersjonowane konfiguracje promptów, testy regresyjne parsera i szablonów raportów.
- Proaktywne alerty tylko dla zdarzeń o wysokiej istotności względem portfela, aby ograniczać szum.
- Rozszerzenie analizy o porównania między raportami, zmianę sentymentu i śledzenie najważniejszych tematów portfela.

**Gotowość:** system nie tylko odpowiada, ale też proaktywnie wskazuje zdarzenia, które naprawdę mogą zmienić obraz portfela.

## Faza 6 — Pro

- Wiele portfeli lub wielu użytkowników, role i rozdzielenie danych.
- Wiele dostawców, kontrola jakości/uzgadnianie wycen i wymienny provider routing.
- Powiadomienia konfigurowalne, raporty cykliczne i zaawansowane reguły.
- Monitoring, odtwarzanie po awarii, polityki retencji i udokumentowany plan aktualizacji.
- Opcjonalne przyszłe kanały/interfejsy tylko po osobnej decyzji (Telegram pozostaje główny, dopóki nie postanowimy inaczej).

## Następne kroki implementacyjne

> Status aktualizacji zakresu (2026-10-26): punkty 1–6 zostały porzucone; punkt 8 zrealizowany; otwarte pozostają punkty 7 i 9.

1. ~~Doprecyzować kontrakt raportu dziennego: sekcje, maksymalna długość, godzina wysyłki, fallback przy brakach danych.~~ **PORZUCONE**
2. ~~Wybrać minimalny zestaw źródeł danych dla briefingu: earnings calendar, news feed, ceny/FX, mapowanie holdings ETF.~~ **PORZUCONE**
3. ~~Dodać model danych dla `daily_reports`, `market_events`, `portfolio_snapshots` i pamięci konwersacyjnej.~~ **PORZUCONE**
4. ~~Zaprojektować moduły `daily_brief_generator`, `portfolio_context_builder`, `conversation_memory_manager` i `llm_analyst_service`.~~ **PORZUCONE**
5. ~~Określić, które odpowiedzi mają być deterministyczne, a które mogą przechodzić przez LLM.~~ **PORZUCONE**
6. ~~Zdefiniować testowe scenariusze użytkownika: poranny briefing, pytanie o wpływ wyników spółki, porównanie z wcześniejszą tezą.~~ **PORZUCONE**
7. Dodać raport dnia bieżącego `/today`. **OTWARTE**
8. Dodać kalkulację wyniku pozycji walutowej. **GOTOWE** — `/portfolio/fx-impact` i `/portfolio/currency-exposure`: PLN, bieżące ilości, dwa ostatnie pomiary cen, dekompozycja cena/FX, waluta ekonomiczna → nominowana → `unpriced`, automatyczne śledzenie FX, direct lub cross wyłącznie przez EUR (bez USD jako pośrednika). Szczegóły i ograniczenia: [API](API_ENDPOINTS.md#wpływ-fx-i-ekspozycja-walutowa-dostępne).
9. Rozszerzyć natural processing o wszystkie dostępne metody: `/daily`, `/quota`, `/portfolio`. **OTWARTE** — raporty FX/ekspozycji obsługują już deterministyczne zapytania „podaj mi wpływ fx” i „daj mi raport ekspozycji na waluty”.

## Poza zakresem bazowym

- Automatyczne składanie zleceń u brokera.
- Automatyczne wykonywanie zmian przez LLM bez zatwierdzenia.
- Budowanie produktu głównie wokół dywidend, opłat i księgowości, jeśli nie wspierają nadrzędnej funkcji briefingu i Q&A.
- Założenie, że dowolny publiczny projekt zastępuje profesjonalny/licencjonowany feed rynkowy.
- Dashboard WWW i e-mail — nie są planowane w przyjętym założeniu.

## Kryteria między fazami

Nie przechodź dalej, dopóki poprzedni etap nie ma testów krytycznych ścieżek, walidacji idempotencji potwierdzeń, odtwarzalnych kopii, obsługi nieaktualnych danych oraz dokumentacji konfiguracji i ograniczeń.