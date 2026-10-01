# Interfejs Telegram

> **Założenie produktowe:** Telegram jest głównym interfejsem Eclipsis. Nie planujemy dashboardu WWW ani e-maila w MVP.

## Zasada działania

Użytkownik może wpisać komendę lub zwykłe zdanie. Pytania informacyjne mogą otrzymać odpowiedź bez modyfikowania danych. Każda operacja zmieniająca portfel, watchlistę lub ustawienia wymaga osobnego potwierdzenia przyciskami inline.

```text
Użytkownik → Telegram → kontrola telegram_user_id
                      → rozpoznanie komendy / języka naturalnego
                      → odpowiedź informacyjna LUB propozycja działania
                      → deterministyczna walidacja i ostrzeżenia
                      → [Zatwierdź] [Anuluj] [Edytuj]
                      → ponowna walidacja i zapis
                      → potwierdzenie wyniku
```

## Komendy jawne (proponowane)

| Komenda | Działanie |
|---|---|
| `/start` | Informacja powitalna i dostępne komendy |
| `/help` | Pomoc |
| `/portfolio` | Podsumowanie portfela |
| `/watchlist` | Lista obserwowanych |
| `/watch SYMBOL` | Propozycja dodania do obserwacji |
| `/unwatch SYMBOL` | Propozycja usunięcia z obserwacji |
| `/add SYMBOL ILOŚĆ @ CENA WALUTA` | Propozycja dodania pozycji |
| `/edit ...` | Propozycja edycji pozycji; dokładny format do ustalenia |
| `/remove SYMBOL` | Propozycja usunięcia pozycji |
| `/settings` | Odczyt ustawień |
| `/config alert PROCENT` | Propozycja zmiany progu alertu |
| `/config currency KOD` | Propozycja zmiany waluty bazowej |
| `/cancel` | Anulowanie bieżącej propozycji, jeśli istnieje |

Nazwy komend i argumenty należy ustalić przed implementacją. Wartości niejednoznaczne bot ma doprecyzować, a nie zgadywać.

## Naturalny język

Przykład:

```text
Użytkownik: Dodaj do portfela 10 akcji VWCE po 108 euro
Bot: Proponuję dodać 10 VWCE po 108 EUR.
     Ostatnia znana cena: 110.50 EUR (10:00 UTC). Potwierdzić?
     [✅ Zatwierdź] [✏️ Edytuj] [❌ Anuluj]
```

Możliwe intencje:

- portfel: dodaj / edytuj / usuń pozycję;
- obserwacja: obserwuj / przestań obserwować;
- ustawienia: próg alertu / waluta bazowa;
- odczyt: pokaż portfel, watchlistę, ustawienia;
- pytanie analityczne: obliczenia Analytics, odpowiedź z oznaczeniem aktualności.

LLM zwraca typowaną propozycję lub pytanie o brakujące informacje. Kod aplikacji sprawdza instrument, format liczb, walutę, zakresy oraz bieżący stan. Model nie wykonuje zapisu.

## Zatwierdzenie i ryzyka

- Każde potwierdzenie jest wyraźne — również dla małych zmian.
- Dodatkowe ostrzeżenie wymagane przy dużej wartości, znacznej różnicy od ostatniej znanej ceny, usuwaniu/operacji krytycznej albo brakujących/starych danych.
- Ostrzeżenia informują, ale nie znoszą walidacji domenowej. Niebezpieczna lub niepoprawna operacja nie może zostać zatwierdzona.
- Przyciski są powiązane z `pending_action_id`, właścicielem i terminem ważności. Odrzuć callback innego użytkownika, powtórne kliknięcie i wygasłą propozycję.
- „Edytuj” rozpoczyna nową walidację i pokazuje zaktualizowane podsumowanie do ponownego potwierdzenia.
- Sprzedaż/zmiana pozycji wymaga precyzyjnego modelu transakcji; nie interpretuj skrótowych wiadomości niejednoznacznych jako zlecenia.

## Zasady UX i Telegrama

- Utrzymuj wiadomości krótkie; porcjuj większe raporty zgodnie z limitem Telegrama i bez dzielenia środka tabeli.
- Używaj stałego formatowania, numerów tysięcy i jawnego kodu waluty; unikaj niejednoznacznych separatorów dziesiętnych.
- Edytuj oryginalną wiadomość z propozycją, jeśli to możliwe; po zakończeniu usuń lub wyłącz przyciski.
- Przy braku danych odpowiadaj, że wycena jest niedostępna/nieaktualna, podając jej znacznik czasu.
- Polling jest prostym wyborem dla prywatnego Raspberry Pi i nie wymaga publicznego portu; webhook wymaga publicznego HTTPS.
- Ogranicz bot do dozwolonych identyfikatorów Telegrama. Nie przyjmuj autoryzacji wyłącznie po nazwie użytkownika.

## Przypadki brzegowe

```text
Nieznany symbol       → zapytaj o rynek/identyfikator, nic nie zapisuj
Brak ilości lub ceny  → dopytaj o brakujące pole
LLM niedostępny       → komendy jawne i komunikat o ograniczeniu
Cena nieaktualna      → pokaż timestamp; nie twierdź, że jest bieżąca
Powtórzony callback   → pokaż poprzedni wynik, nie wykonuj drugi raz
Nieautoryzowany user  → odmowa bez ujawniania informacji portfelowych
```

