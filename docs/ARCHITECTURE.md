# Architektura Eclipsis

> **Status dokumentu:** proponowany projekt. Repozytorium nie zawiera jeszcze implementacji systemu, dlatego poniższe decyzje są punktem wyjścia do realizacji, a nie opisem działającego wdrożenia.

## Cel i założenia

Eclipsis to osobisty asystent portfela inwestycyjnego uruchamiany lokalnie, docelowo na Raspberry Pi. **Telegram jest głównym i jedynym interfejsem użytkownika w MVP** — nie zakładamy hostingu WWW ani raportów e-mail. Użytkownik może pytać o portfel, obserwować walory i zlecać operacje w języku naturalnym lub komendami. Każda zmiana danych wymaga jawnego potwierdzenia.

System ma oddzielać:

- stan portfela i ustawienia, przechowywane w PostgreSQL;
- pobieranie i oznaczanie czasem danych rynkowych;
- deterministyczne obliczenia od generowania tekstu przez LLM;
- interpretację zamiaru od wykonania operacji;
- zewnętrzne źródła danych od logiki domenowej.

## Widok systemu

```text
┌──────────────────┐       Telegram Bot API
│ Użytkownik       │◄─────────────────────────┐
└────────┬─────────┘                          │
         │ wiadomość / callback               │ odpowiedź / klawiatura
         ▼                                    │
┌────────────────────────────────────────────┴─────┐
│ Telegram Interface                                │
│ routing komend • kontrola dostępu • potwierdzenia │
└────────┬───────────────────────┬──────────────────┘
         │                       │
         ▼                       ▼
┌────────────────────┐   ┌────────────────────────┐
│ Conversation       │   │ Action Workflow        │
│ Service            │   │ walidacja → pending    │
└────────┬───────────┘   │ → zatwierdzenie → zapis│
         │               └──────────┬─────────────┘
         ▼                          │
┌────────────────────┐              │
│ LLM Service        │              │
│ odpowiedzi /       │              │
│ strukturyzowany    │              │
│ zamiar (bez zapisu)│              │
└────────┬───────────┘              │
         │                           │
         └──────────────┬────────────┘
                        ▼
┌───────────────────────────────────────────────────┐
│ Domain Services: Portfolio • Analytics • Reports  │
└──────────────────────┬────────────────────────────┘
                       ▼
               ┌───────────────┐
               │ PostgreSQL    │
               │ źródło prawdy │
               └───────┬───────┘
                       ▲
          ┌────────────┴─────────────┐
          │                          │
┌─────────┴────────┐       ┌─────────┴────────┐
│ Data Collector   │       │ Scheduler        │
└─────────┬────────┘       └──────────────────┘
          │ API dostawców / źródła publiczne
          ▼
  ceny • kursy • metadane
```

## Przepływy danych

### Pytanie o portfel

```text
Wiadomość Telegram
  → uwierzytelnienie nadawcy i wczytanie kontekstu rozmowy
  → pobranie spójnych danych portfela oraz aktualnych wycen
  → obliczenia Analytics (wartości i ekspozycje)
  → opcjonalna synteza odpowiedzi przez LLM
  → odpowiedź Telegram z informacją o czasie/źródle danych
```

Obliczenia finansowe wykonują moduły domenowe na typach dziesiętnych. LLM nie jest źródłem cen ani kalkulatorem będącym źródłem prawdy.

### Zmiana portfela lub ustawień

```text
Żądanie użytkownika
  → parser komendy lub LLM zwracający ograniczony, typowany zamiar
  → walidacja pól, instrumentu, uprawnień, duplikatów i ryzyka
  → zapis pending_action i pokazanie podsumowania
  → callback „Zatwierdź” / „Anuluj” (powiązany z właścicielem i terminem ważności)
  → ponowna walidacja → transakcja PostgreSQL → audit log
  → unieważnienie odpowiedniego cache → potwierdzenie
```

Brak potwierdzenia, wygaśnięcie propozycji, niejednoznaczność albo błąd walidacji nie może zmienić portfela. Callback potwierdzający można wykonać tylko raz (idempotencja).

### Zbieranie danych i harmonogram

```text
Scheduler → zadanie collect → Data Collector → adapter źródła
                                             ↓
                                  walidacja i normalizacja
                                             ↓
                            zapis quote / FX / status zadania
                                             ↓
                            raport / alert (jeśli skonfigurowany)
```

Źródła danych są wymienne. Częstotliwość odświeżania i dozwolone użycie danych zależą od dostawcy. Brak lub nieaktualność danych muszą być widoczne — nie wolno prezentować starej ceny jako bieżącej.

## Granice zaufania i niezawodność

- Akceptuj aktualizacje Telegrama wyłącznie od skonfigurowanych `user_id`; nie ufaj nazwie użytkownika jako jedynej kontroli dostępu.
- Sekrety trzymaj poza repozytorium (np. plik `.env` chroniony uprawnieniami lub Docker secrets).
- Odpowiedź LLM traktuj jako niezaufane dane: waliduj schemat i dozwolone enumy; model nie dostaje bezpośredniego dostępu do SQL ani narzędzi wykonujących zapis.
- Zatwierdzenie wiąż z konkretnym użytkownikiem, identyfikatorem akcji, podsumowaniem i terminem ważności. Po zmianie danych bazowych wymagaj ponownego potwierdzenia.
- Stosuj timeouty, ograniczenia ponowień i backoff dla zewnętrznych API. Błędy jednego źródła nie mogą usuwać ostatniego poprawnego odczytu.
- Cache jest optymalizacją, nie źródłem prawdy; ustaw TTL i unieważniaj go po zmianie danych.
- Loguj zdarzenia operacyjne bez tokenów i wrażliwej treści rozmów. Ogranicz retencję i kopie zapasowe.

## Decyzje do potwierdzenia przed wdrożeniem

1. Dostawcy cen, kursów walut i metadanych oraz ich warunki/licencje.
2. Czy portfel ewidencjonuje pozycje bieżące, czy transakcje (zalecane: transakcje jako źródło wyliczanych pozycji).
3. Dostawca LLM, lokalny lub zewnętrzny, koszt i zasady prywatności.
4. Czy `@xbtlin/ai-berkshire` będzie zintegrowany jako narzędzie researchowe. Trzeba zweryfikować licencję, interfejs, zależności, klucze i aktualne możliwości; nie zakładamy, że zastępuje feed cen.
5. Strefa czasowa, waluta bazowa, progi alertów, zasady wygaśnięcia potwierdzeń i retencja danych.

## Praktyczne notatki

- Uruchamiaj aplikację i PostgreSQL w Docker Compose; utrzymuj wolumen bazy i regularne kopie zapasowe poza urządzeniem.
- Zacznij od prostego procesu aplikacji i tabeli zadań; kolejkę zewnętrzną dodawaj dopiero przy rzeczywistej potrzebie.
- PostgreSQL może zapewnić trwały cache MVP. Redis nie jest wymagany na starcie.
- System dostarcza informacje i narzędzia ewidencyjne, nie rekomendacje ani automatyczne zlecenia brokerskie.

