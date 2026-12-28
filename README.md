# Okazje dla ekipy

Dwa razy dziennie szuka tanich lotów w obie strony z LUZ, Warszawy, Modlina, Rzeszowa, Krakowa, Katowic, Wrocławia, Poznania, Gdańska i Berlina,
wysyła alerty na Telegram i buduje stronę `public/index.html`.

## Co jest okazją
Cena w progu dla odległości **i** co najmniej 20% poniżej typowej ceny trasy (mediana z historii
lub z bieżących terminów; przy weryfikacji - zakres z Google Flights). Od 40% to super okazja.
Gdy brak danych o typowej cenie, decyduje sam próg. Ustawienia w `config.toml`.

## Łączone bilety
Start -> węzeł (MIL, LON, ROM, BCN, VIE, BUD) -> cel, jako dwa osobne bilety na to samo lotnisko węzła,
z zapasem 4-36 h. Przewoźnik drugiego biletu nie odpowiada za spóźnienie pierwszego.

## Test bez kluczy
    python3 okazje.py --demo      # wymaga Pythona 3.11+, dane są zmyślone

## Klucze
1. **Travelpayouts** (wymagany, darmowy): załóż konto na travelpayouts.com,
   dołącz do programu Aviasales i skopiuj token API z profilu.
2. **Telegram**: w @BotFather wpisz /newbot i skopiuj token. Dodaj bota do grupy ze znajomymi,
   napisz w grupie /start, otwórz https://api.telegram.org/bot<TOKEN>/getUpdates
   i odczytaj `chat.id` (dla grup liczba ujemna).
3. **SerpApi** (opcjonalny, zalecany): darmowy klucz z serpapi.com - sprawdza cenę przed alertem.

## Uruchomienie A: GitHub (nie potrzebujesz serwera)
Wrzuć folder do repozytorium, w Settings > Secrets and variables > Actions dodaj
TRAVELPAYOUTS_TOKEN, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, SERPAPI_KEY.
W Settings > Pages ustaw źródło "GitHub Actions". Potem Actions > okazje > Run workflow.
Na darmowym planie GitHub Pages wymaga publicznego repozytorium, więc strona i historia
alertów będą publiczne (klucze w Secrets pozostają ukryte).

## Uruchomienie B: własny serwer (Linux)
Zapisz klucze w pliku `.env` (linie `NAZWA=wartość`, `chmod 600 .env`) i dodaj do `crontab -e`:

    17 7,18 * * * cd /sciezka/okazje && set -a && . ./.env && set +a && python3 okazje.py >> okazje.log 2>&1

Stronę serwuj z katalogu `public/` (np. `python3 -m http.server -d public 8080` w sieci domowej).

## Ograniczenia
- Ceny z Travelpayouts to cache wyszukiwań innych użytkowników (kilka dni wstecz).
  Status "z cache" oznacza, że cena może już nie istnieć.
- Mało popularne trasy (np. z Lublina) mogą mieć mało danych albo żadnych.
- Ceny zwykle nie obejmują większego bagażu.
- Ryanair nie jest odpytywany bezpośrednio (regulamin tego zabrania bez licencji).
