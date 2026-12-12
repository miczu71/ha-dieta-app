# Dziennik zmian

## 0.14.0 — encja „Ostatni udany import”

- Nowa encja `sensor.dieta_last_ok`: kiedy ostatnio wszystkie połączone konta Garmin zsynchronizowały się bez błędu; atrybuty `last_attempt` i `last_error`. Wymaga brokera MQTT w Home Assistant.

## 0.13.1 — usunięte stare tokeny

- Przy starcie add-on kasuje nieużywane już tokeny i ciasteczka Zepp oraz tokeny zapisu do Garmina, także z kopii bazy sprzed migracji w `/data`. Historia pomiarów zostaje. Po powrocie do 0.12.1 konta trzeba by połączyć od nowa.

## 0.13.0 — waga z add-onu Weight Sync

- Waga i skład ciała pochodzą z encji add-onu Weight Sync (co 15 minut); historia i wykresy zostają, ręczny wpis działa jak dotąd.
- Usunięte: sekcje „Konto Zepp” i „Zapis ważeń do Garmina” oraz opcje `zepp_enabled` i `zepp_sync`. Jedno i drugie przejmuje Weight Sync. Odczyt kalorii i kroków z Garmina („Konto Garmin”) bez zmian.
- Bez zależności `garminconnect`.

## 0.12.1 — nowa ikona w pasku bocznym

- Ikona w pasku bocznym HA: `fav:fork-knife` zamiast `mdi:silverware-fork-knife`. Wymaga własnego zestawu ikon `fav:` w Home Assistant; bez niego pozycja menu nie ma ikony.

## 0.12.0 — ocena dni na wykresach Garmina

- Kroki: słupki w trzech odcieniach względem celu dnia z Garmina (poniżej 50%, 50–99%, od 100%) i schodkowa linia celu, która pokazuje, jak zmieniał się w czasie.
- Spalone kcal: trzy odcienie względem mediany z 28 poprzednich pełnych dni (poniżej 90%, 90–110%, powyżej 110%) i linia mediany. Przy mniej niż 14 pełnych dniach słupek jest szary.
- Cel kroków widać też na „Dziś” („kroki: X / Y”) i w tabeli 14 dni (kolumna „Cel”).
- Pierwsza synchronizacja po aktualizacji jednorazowo pobiera 120 dni historii.
- Migracja bazy v17 (kopia `dieta.db.pre-v17` przed migracją).

## 0.11.1 — dymki na wykresach Garmina

- Najechanie albo stuknięcie w dzień na wykresie spalonych kcal i kroków pokazuje datę i wartość.
- W Profilach sekcja „Aktywność (Garmin)” (wykresy i tabela 14 dni) stoi nad ręcznym wpisem wagi.

## 0.11.0 — start na „Dziś”, historia Garmina, zapis ważeń do Garmin Connect

- Panel otwiera się na „Dziś”; menu: Dziś, Plan, Lista, Bilans, Co kupujemy, Katalog, Profile. Formularz ręcznej wagi jest zwinięty.
- Profile: wykresy spalonych kcal i kroków z 90 dni oraz tabela ostatnich 14 dni z Garmina. Mięśnie z Zepp to kilogramy — pokazywane jako % wagi (i kg).
- „Zapis ważeń do Garmina”: logowanie e-mailem i hasłem (z kodem MFA), hasło nie jest zapisywane. Nowe ważenia z Zepp i ostatnie 90 dni trafiają do Garmin Connect (nieoficjalne API). Po wygaśnięciu logowania przychodzi jedno powiadomienie.
- Cookidoo: ponowna wysyłka zmienia tylko to, co trzeba (odhaczone pozycje zostają), czeka na trwający import; plan można edytować w trakcie importu.
- Poprawki: błąd wyszukiwania celowanego nie kasuje importu, tytuł wpisu bierze nazwę szablonu tylko po „Wczytaj”, szukanie wartości odżywczych ma limit czasu.
- Migracja bazy v16 (kopia `dieta.db.pre-v16` przed migracją).

## 0.10.0 — kolejność dnia, szukanie w Cookidoo, szybszy Plan

- Zakładka Plan otwiera się wielokrotnie szybciej (wsadowe odczyty z bazy i pamięć danych o składnikach).
- Posiłki w każdym widoku idą w kolejności dnia: śniadanie, II śniadanie, obiad, podwieczorek, kolacja.
- „Cofnij” przy zatwierdzonym planie cofa zatwierdzenie (plan wraca do szkicu, wpisy Diety znikają z Cookidoo). Cofnij działa o jeden krok: po wymianie w zatwierdzonym planie najpierw cofa wymianę.
- Przepisy BLW i dla niemowląt (tytuł lub tag) oraz „dla dzieci” w tytule planer pomija, chyba że mają serce; w Katalogu mają oznaczenie „dla dzieci”.
- Katalog: „Szukaj w Cookidoo” — wyszukiwanie frazą i dodawanie przepisu z sercem, poza dziennym limitem importu.
- Nocny import z Cookidoo przeznacza około połowy limitu na przepisy z często kupowanymi składnikami (ocena co najmniej 4).
- Poprawki: „← Katalog” wraca z filtrami i stroną, nazwy szablonów i wpisów po edycji, czyszczenie wagi sztuki, lista pominiętych pozycji w „Opisz posiłek”, brak błędu 500 po usuniętej przekąsce, „Własne posiłki” w jednej kolumnie.

## 0.9.0 — Garmin Connect w bilansie kcal

- Sekcja „Konto Garmin” w profilu osoby: wklejasz klucz Personal API Token z Garmin Connect, dane pobierają się co godzinę (30 dni wstecz).
- TDEE jako średnia spalonych kcal z ostatnich 14 dni zamiast BMR × aktywność, gdy jest co najmniej 10 pełnych dni; przełącznik „Używaj TDEE z Garmina” wraca do aktywności z profilu.
- „Dziś” pokazuje spalone kcal (dla trwającego dnia „do HH:MM”), różnicę zjedzone − spalone, kroki i minuty aktywności; „Bilans” ma kolumnę spalone. Brak danych to „—”, a różnica pojawia się tylko przy zapisanych posiłkach.
- Po wygaśnięciu klucza: status „Klucz do odnowienia” i jedno powiadomienie.
- Klucz i token zostają w bazie w `/data` (trafiają do kopii zapasowych HA).
- Migracja bazy v15 (kopia `dieta.db.pre-v15` przed migracją).

## 0.8.0 — przepisy z Cookidoo

- Nowe źródło katalogu `cookidoo`: przepisy z Twoich kolekcji, kolekcji Cookidoo i wyszukiwania, z kcal i makro ze źródła. Wymaga subskrypcji i korzysta z nieoficjalnego API.
- Opcje add-onu: `cookidoo_email`, `cookidoo_password`, `cookidoo_daily_limit` (domyślnie 40). Bez loginu źródło jest pomijane.
- Opcja `cookidoo_min_per_week` (domyślnie 3, 0 = wyłączone): planer dobiera co najmniej tyle posiłków z Cookidoo, o ile pasują kcal i znajomość; wymiany nie schodzą poniżej minimum, gdy jest zamiennik.
- Odrzucone hasło: komunikat w Katalogu, kolejna próba następnego dnia albo po restarcie add-onu. Chwilowa niedostępność Cookidoo nie blokuje logowania. Po usunięciu loginu z opcji token znika z bazy.
- Przepis, którego nie udaje się pobrać, idzie na koniec kolejki, a po 3 różnych dniach z błędem jest pomijany na 30 dni. Błąd części listowania nie kasuje reszty listy.
- „Zatwierdź” zapisuje przepisy z Cookidoo do kalendarza „Mój tydzień”, a składniki do kupienia jako dodatkowe pozycje listy zakupów; ponowne zatwierdzenie i „Cofnij” aktualizują tylko wpisy dodane przez Dietę. Po wygenerowaniu i wymianie ekran Plan pokazuje baner, a po błędzie przycisk „Wyślij ponownie”.
- Migracja bazy v14 (kopia `dieta.db.pre-v14` przed migracją).

## 0.7.0 — własne posiłki i przekąski

- W Profilach każda osoba zaznacza, które posiłki przygotowuje sama; planer ich nie planuje, a „Dziś”, „Bilans” i poranne powiadomienie je liczą.
- Własny posiłek i dowolną liczbę przekąsek wpisujesz ze składników (g albo sztuki): kcal i makro liczą się same, można też wpisać „też dla” drugiej osoby.
- Szablony („Moje posiłki”): zapis, wpis jednym dotknięciem, wczytanie i usunięcie.
- „Opisz posiłek”: opis tekstem wypełnia składniki (wymaga skonfigurowanego LLM); nic nie zapisuje się bez „Zapisz”.
- Składnik o nowej nazwie zostaje osobnym składnikiem; niepewne wartości z Open Food Facts lub AI trafiają do „Do zatwierdzenia”.
- Migracja bazy v13 (kopia `dieta.db.pre-v13` przed migracją).

## 0.6.2 — szybsze zakładki

- Zakładki otwierają się dużo szybciej: licznik „do decyzji” w menu i statystyki zakupów nie przeliczają całej bazy przy każdym wejściu.
- Katalog pokazuje po 50 przepisów na stronę („Poprzednie” / „Następne”), z zachowaniem filtrów.

## 0.6.1 — domknięcie: kcal, waga, Zepp, odporność

- Propozycja kcal liczona od celu automatycznego, więc po „Zastosuj” nie kumuluje się przy tym samym trendzie.
- Formularz ręcznej wagi jest zwinięty u osoby z połączonym Zepp i znaną wagą; rozwinięty bez Zepp albo bez wagi.
- Zmiana konta/członka Zepp i jawne odłączenie kasują stare pomiary Zepp tej osoby (ręczne wagi zostają); dotyczy też logowania
  kodem z e-maila. Wygasła sesja niczego nie kasuje.
- Odporność: limit rozmiaru odpowiedzi (Zakupy, Zepp, LLM), przekierowania Zakupów tylko na ten sam host (bez downgrade https→http),
  nazwy do promptu LLM są oczyszczane, logi błędów LLM z kodem HTTP, `role="alert"` w komunikatach błędów, strona główna nie blokuje serwera.
- Wewnętrzne: wspólny parser dat, liczniki kolejki przez COUNT, testy brzegowe.

## 0.6.0 — konto Zepp: historia wagi i składu ciała

- W Profilach połączysz własne konto Zepp (e-mail, hasło, jednorazowy kod z e-maila). Hasło nie jest zapisywane; zostają tylko ciasteczka
  logowania i token w `/data` (trafiają do kopii zapasowych HA). Każda osoba łączy swoje konto.
- Pełny import historii wagi i składu ciała (tłuszcz, mięśnie, woda, kości, trzewny, BMI i inne), potem synchronizacja co 6 h
  i przycisk „Synchronizuj teraz”. Dzienna waga trafia do wagi w Diecie; ręczny wpis z tego dnia ma pierwszeństwo.
  Gdy Xiaomi unieważni sesję, pojawia się „Połącz ponownie” i jedno powiadomienie push.
- Cel kcal liczy BMR wzorem Katch-McArdle, gdy pomiar składu ciała ma ≤14 dni i wiarygodny % tłuszczu (3–60); inaczej Mifflin.
  Karta pokazuje użyty wzór i wiek pomiaru.
- Wykres wagi, % tłuszczu i mięśni (90 dni) oraz rozwijana historia pomiarów.
- Propozycja korekty kcal wg 3-tygodniowego trendu wagi (przycisk „Zastosuj”, zakres 800–6000, nic automatycznie).
- Opcje add-onu: `zepp_enabled` (sekcja w Profilach), `zepp_sync` (synchronizacja w tle).
- Migracja bazy v12 (kopia `dieta.db.pre-v12` przed migracją).

## 0.5.2 — zmiana nazwy osoby w ustawieniach

- Formularz zmiany nazwy osoby jest schowany w zwijanej sekcji „Ustawienia” na karcie osoby w Profilach (dawniej „Profil”),
  zamiast leżeć na wierzchu. Zapis działa tak samo.

## 0.5.1 — poprawka przekierowania po zapisie

- Zapis profilu, wagi i nazwy osoby kończył się stroną `{"detail":"Not Found"}`: dane się zapisywały, ale przeglądarka
  dostawała adres przekierowania liczony od URL-a zapisu (`/profile/`, `/weight/`, `/person/1/`), który nie istnieje.
  Teraz po zapisie wracasz na stronę Profili (także pod prefiksem Ingress).

## 0.5.0 — nazwy osób i wiek z daty urodzenia

- Nazwy osób wpisujesz w UI Profili (1–30 znaków, różne dla obu osób, puste pole = domyślna z opcji add-onu albo „Osoba N”);
  zmiana działa od razu na ekranach Plan, Dziś, Bilans, Profile i w powiadomieniu push, bez restartu.
- Wiek liczy się z daty urodzenia (pole daty w Profilach, wiek 10–120 lat, nie z przyszłości); karta, Dziś i Bilans liczą wiek z dzisiejszej daty,
  plan z dnia generowania (cele zostają zamrożone w planie).
- Migracja istniejących profili: data urodzenia = 1 lipca roku wynikającego z dotychczasowego wieku, oznaczona jako przybliżona
  (baner „Data przybliżona — wpisz prawdziwą”); cele kcal po migracji bez zmian.
- Migracje bazy 10 i 11 (kopie `dieta.db.pre-v10`, `dieta.db.pre-v11`); kolumna `age` zostaje (kompatybilność wstecz).

## 0.4.1 — hartowanie klienta Zakupów i widoczne błędy synchronizacji (wymaga Zakupów 1.12.1)

- Klient Zakupów nie podąża za przekierowaniami (nagłówek Bearer nie trafi pod obcy host); 3xx to czytelny błąd.
- Zlecenie cen półkowych wysyła tylko listę EAN-ów (sklep wybiera Zakupy z własnych ustawień).
- Pusty katalog z Zakupów to błąd synchronizacji („pusty katalog”): poprzedni snapshot i współczynnik Frisco zostają.
- Nazwy produktów z feedu są czyszczone przed promptem mapowania LLM (znaki sterujące, separator `||`, limit 120 znaków).
- Ekrany „Kupujemy” i „Lista” pokazują baner, gdy zawiodła synchronizacja katalogu cen, cen półkowych albo kolejki cen
  (wcześniej błąd był tylko w bazie).

## 0.4.0 — ceny: katalog Frisco, Biedronka po EAN, plakietki źródeł (wymaga Zakupów 1.12.0)

- Wydanie zbiorcze E6b.2–E6b.4 (poniżej). Przy wydaniu: jeden GET półki Biedronki zamiast dwóch, kolejka EAN odrzuca niepoprawne EAN-y (Zakupy odrzucają całe zlecenie), podział pokrycia liczony w Pythonie.

### E6b.4
- Lista zakupów: plakietka źródła ceny (paragon, stary paragon, Biedronka, promocja „do <data>”, szacunek), „≈” przed kosztem szacunku, „—” zamiast „bez ceny”; pasek kosztu pokazuje podział pokrycia wg źródeł (plan tygodnia też, chip sesji bez cen to „—”).
- Komunikaty todo: „Wysłano X z Y pozycji” (także przy częściowej porażce).
- Ekran „Do zatwierdzenia”: kolejka mapowań katalogu Frisco (`pending`) — zatwierdź składnik albo „To nie ten składnik”; liczona w chipie kolejki.

### E6b.3b
- Nocna kolejka odczytu cen Biedronki: składniki zatwierdzonego planu (bieżący i następny tydzień), potem katalog; zlecenie `POST /api/v1/shelf` w Zakupach (do 100 EAN, bez świeżych ≤7 dni i „brak w Biedronce”). Zakupy 1.12.0 muszą wyjść przed tą wersją Diety (bez POST Dieta dostaje 405 i zapisuje błąd w meta, nic się nie psuje).
- Przycisk „Odśwież ceny planu” na ekranie „Co kupujemy” zleca odczyt tylko cen planu (wynik przyjdzie nocą lub przy następnym odświeżeniu).
- Lista „brak w Biedronce” (`absent` z `GET /api/v1/shelf`) zapisywana w meta; nie jest pobierana ręcznym odświeżeniem katalogu.

### E6b.3
- Koszt planu i lista zakupów liczą cenę składnika kaskadą: paragon z ostatnich 30 dni (ostatnia cena; gdy < 0,8 × mediany to promocja/kupon, więc mediana) → cache cen Biedronki z Zakupów (do 7 dni; promocja tylko gdy okno przecina tydzień planu i nie „tylko z kartą”) → starszy paragon (do 180 dni, mediana) → Frisco ≈ (× współczynnik; oznaczone jako szacunek). Każda cena niesie źródło i datę (UI w E6b.4, do tego czasu koszt może różnić się od 0.3.0).
- Migracja bazy v9 (tabela `shelf_item`, cache Biedronki z `GET /api/v1/shelf`; przed nią kopia `dieta.db.pre-v9`).
- Katalog Frisco odświeża się z nocnej pętli raz na 7 dni; przycisk odświeżenia zakupów pobiera go od razu. Cache Biedronki jest pobierany przy każdym odświeżeniu (tani GET).
- Współczynnik Frisco liczy też pakowane bez gramatury (z masy sztuki składnika).

### E6b.2
- Katalog cen Frisco (z Zakupów, `/api/v1/catalog`): migracja bazy v8 (tabele `catalog_item`, `catalog_map`; przed nią kopia `dieta.db.pre-v8`), mapowanie produktów na składniki przepisów (ścisłe = `rule`, luźne przez AI = `ai`/`excluded`/`pending`; bez LLM luźne czekają), współczynnik „cena z paragonu / cena Frisco” (mediana z par EAN, `meta.frisco_factor_json`). Synchronizacja po przycisku odświeżenia zakupów. Ceny nie wchodzą jeszcze do kosztu planu ani UI (E6b.3/E6b.4).

## 0.3.0 (2026-11-23)
- Ekran „Lista”: lista zakupów z zatwierdzonego planu (sesje wielodniowe scalone, masy składników skalowane do porcji), z podziałem na „Do kupienia”, „Pewnie masz” (składniki kupione niedawno, przycisk „Dodaj jednak”) i „Bez ceny”; odhaczanie pozycji. Przycisk „Wyślij do todo HA” wysyła pozycje do listy z opcji `todo_entity` (nic nie idzie automatycznie; wysłane nie idą drugi raz).
- Koszt planu: mediana ceny płaconej z paragonów (zł/100 g) × masa składnika; pasek kosztu w Planie i koszt sesji z **pokryciem %** (udział masy z ceną). Ceny pakowanych bez gramatury w nazwie liczone z masy sztuki (nie dla opakowań „N szt.”). Wymaga **Zakupów 1.11.0** (pola `unit_price`/`last_unit_price`/`is_weight` w `/api/v1/purchases`); ze starszym Zakupami ceny nie są dostępne.
- Opcja `cheaper_mode` (domyślnie wyłączona): planer premiuje przepisy ze składnikami „w domu”.
- Migracja bazy v7 (ceny w tabeli zakupów, stan listy `shopping_state`): **po aktualizacji nie wracaj do 0.2.0**.
- Znane: koszt to szacunek z cen płaconych (ceny półkowe i promocje — osobny etap); linie bez składnika w słowniku i bez ilości nie wchodzą do listy ani kosztu; „wysłano” oznaczane po odpowiedzi HA, więc po przekroczeniu czasu pozycja może zostać wysłana drugi raz.

## 0.2.0 (2026-11-23)
- Plan tygodnia (E4): sesje gotowania na kilka dni, wspólne dania ze skalowaniem porcji, wymiana sesji lub dnia, cofnij, zatwierdzenie; opcje slotów (`slot_*_pct`) i planera.
- Realizacja (E5): ekran „Dziś” — odhaczanie per osoba i posiłek: zjedzone / pominięte / zamiennik (nazwa, kcal, makro opcjonalnie), cofnięcie, okno edycji dziś i 7 dni wstecz, tylko zatwierdzony plan. Ekran „Bilans” — kcal i makro dziennie i tygodniowo na osobę, posiłki „bez odpowiedzi” nie liczą się, licznik zostałych porcji z sesji wielodniowych.
- Poranny push z planem dnia na `notify.<usługa>`: opcje `push_notify` (domyślnie `family`, pusta = wyłączony) i `push_time` (07:00); do 3 prób co 10 min przy błędzie, bez nadrabiania po restarcie. Wymaga uprawnienia `homeassistant_api` (dodane) i **restartu add-onu po aktualizacji**; sprawdź, że usługa `notify.family` istnieje albo zmień opcję.
- Migracja bazy v6 (tabela `meal_log`): **po aktualizacji nie wracaj do 0.1.5** — starsza wersja nie zna schematu v6.
- Znane: link w powiadomieniu (ścieżka panelu) niesprawdzony na żywo; odchylenie tygodnia w Bilansie liczy cel wszystkich dni do dziś, także bez odpowiedzi.

## 0.1.5 (2026-11-23)
- Szacunek kcal i makro na porcję dla przepisów bez wartości ze źródła (m.in. cała Ania Gotuje): wartości na 100 g składnika z wbudowanej tabeli, potem Open Food Facts, potem AI; ilości w miarach domowych i sztukach przeliczane na gramy, linie bez ilości szacuje AI (waga 0,5 w pokryciu). Przepisy z kcal ze źródła pozostają bez zmian.
- Przepis z pokryciem masy ≥ 85% (i zgodny z kcal/100 g ze strony Ani, ±25%) dostaje status „szacunek” i wchodzi do planera; pozostałe są „niepełnym szacunkiem” w kolejce do sprawdzenia. W Katalogu: „~420 kcal (szacunek)”, pokrycie, nieznane składniki, „porcje szacowane”, filtr kcal.
- Kolejka zatwierdzania: składniki z niską pewnością lub wartością odstającą (edycja 4 liczb) oraz przepisy z niepełnym szacunkiem. Wartości niewiarygodne (>900 kcal/100 g, ujemne, same zera) nie wchodzą do szacunku.
- Migracja bazy v4 (tabela `ingredient_nutrition`, kolumny szacunku); wersja 0.1.4 odczyta bazę v4.
- Znane: kontrakt pomiaru (≥ 80% przepisów w ±30%) niespełniony dla wszystkich szacunków (68%); przepisy „auto”: mediana błędu 11,5%, 80% w ±30%. Open Food Facts był w pomiarze niedostępny (HTTP 503), więc jego wpływ nie jest zmierzony; szczegóły w `docs/POMIAR_kcal.md`.

## 0.1.4 (2026-11-23)
- Nowe źródło: Ania Gotuje (parser microdata; wartości odżywcze tylko na 100 g, więc przepisy bez kcal na porcję są oznaczone „brak kcal” i pomijane przez planer).
- Policzona Szama: lista przepisów z kanału Atom (30 najnowszych z pełną treścią, bez zapytań o artykuły i bez limitu dziennego) oraz sitemapa dla zaległości; linki z kanału tylko z własnego hosta (https). Gdy padną kanał i sitemapa, przebieg pokazuje przyczynę zamiast „sitemapa nie zawiera przepisów”.
- Domyślny próg znajomości 50% (suwak w opcjach bez zmian); w już zainstalowanym add-onie opcje `familiar_threshold` i `sources` trzeba zmienić ręcznie.
- Aniagotuje: przepis bez składników to błąd przebiegu, nie cichy zapis.

## 0.1.1 (2026-11-22)
- Crawl: po odpowiedzi HTTP 429 (limit tempa serwisu) fetcher odczekuje (nagłówek Retry-After albo 10 s, potem 30 s), ponawia do 2 razy i zwalnia tempo reszty przebiegu; po 3 kolejnych 429 przebieg źródła jest przerywany, a odrzucone zapytania nie zużywają dziennego limitu. Naprawia Policzoną Szamę, która przy 1 zapytaniu/s odrzucała ok. 95% stron.

## 0.1.0 (2026-11-22)
- Katalog (E3): przepisy z Centrum Respo, Lidl Przepisy i Policzonej Szamy z kcal/makro na porcję, znajomość względem zakupów (sort, próg %), filtry (posiłek, źródło, polubione, odrzucone), serce i „nie proponuj” wspólne dla domu, szczegóły ze składnikami; nocny crawl po syncu zakupów (≤ 1 zapytanie/s, robots.txt, limit dzienny) i „Odśwież teraz” per źródło; metadane planera z reguł i AI, kolejka zatwierdzania obejmuje przepisy i ich składniki.
- Odporność crawla i mapowania: awaria LLM nie zalewa kolejki, trwałe błędy 4xx i wygasające pominięcia (30 dni), pusta sitemapa to błąd, przekierowania tylko w obrębie hosta, robots.txt niedostępny blokuje host na przebieg.
- Szkielet add-onu (E1): ingress, opcje, healthcheck.
- Ekran „Profile”: cele kcal i makro dla 2 osób (Mifflin-St Jeor, PAL, tempo), ręczny cel kcal, wpisy wagi z wykresem 90 dni i średnią 7 dni.
