# Dieta

Planer posiłków wielodniowych dla dwóch osób. Profile, katalog przepisów, plan tygodnia, odhaczanie posiłków i bilans.

Wartości kcal są szacunkowe. Aplikacja nie jest poradą medyczną.

## Opcje
- `person_1_name`, `person_2_name` — imiona w panelu. Reszta profilu jest w panelu i w `/data`.
- `log_level` — poziom logów.
- `crawl_daily_limit` — dzienny limit nowych przepisów na źródło (domyślnie 150).
- `familiar_threshold` — domyślny próg znajomości w Katalogu, w % (50).
- `sources` — włączone źródła przepisów: `respo`, `lidl`, `policzona`, `aniagotuje`, `cookidoo`.
- `cookidoo_email`, `cookidoo_password` — konto Cookidoo; puste = źródło `cookidoo` pomijane.
- `cookidoo_daily_limit` — dzienny limit nowych przepisów z Cookidoo (domyślnie 40, najwyżej 200).
- `cookidoo_min_per_week` — minimalna liczba posiłków (dzień × posiłek) z Cookidoo w wygenerowanym tygodniu, o ile pasują kcal i znajomość (domyślnie 3, 0 = wyłączone, najwyżej 35).
- `refresh_time` — godzina nocnego odświeżenia: sync zakupów, potem crawl katalogu.
- `push_notify` — nazwa usługi `notify.<nazwa>` do porannego powiadomienia z planem dnia (domyślnie `family`; pusta = wyłączone). Add-on ma uprawnienie `homeassistant_api` tylko po to, by ją wywołać. Po zmianie opcji zrestartuj add-on.
- `push_time` — godzina porannego powiadomienia (07:00); przy błędzie do 3 prób co 10 minut, bez nadrabiania po restarcie.
- `todo_entity` — encja listy todo HA (np. `todo.zakupy`) dla przycisku „Wyślij do todo HA” w Liście; pusta = przycisk nieaktywny.
- `cheaper_mode` — tryb „taniej”: planer premiuje przepisy ze składnikami, które pewnie macie w domu (domyślnie wyłączony).
- `slot_*_pct` i opcje planera — udział slotów w kcal dnia i parametry układania tygodnia.

## Katalog
Zakładka „Katalog” pokazuje przepisy z kcal i makro na porcję oraz „znajomość”: ile składników (bez podstawowych: sól, pieprz, woda, olej, cukier)
kupujecie. Sort po znajomości, filtr progu, posiłku, źródła, polubionych i odrzuconych (wspólne dla domu). Przepisy bez kcal mają plakietkę „brak kcal”.
Pobieranie: ≤ 1 zapytanie/s, z poszanowaniem `robots.txt`; przepis raz pobrany nie jest pobierany ponownie. „Odśwież teraz” działa w tle.
Niepewne metadane przepisów i niezmapowane składniki trafiają do „Co kupujemy → Do zatwierdzenia”.

### Cookidoo
Źródło `cookidoo` korzysta z nieoficjalnego API, które może przestać działać po zmianie po stronie serwisu; potrzebna jest aktywna subskrypcja Cookidoo. Włączasz je przez `sources` i login (`cookidoo_email`, `cookidoo_password`). Do katalogu trafiają przepisy z Twoich kolekcji, kolekcji Cookidoo i wyszukiwania po kategoriach, z kcal ze źródła, w tempie najwyżej 1 zapytania na sekundę i z niskim limitem dziennym. Opcja `cookidoo_min_per_week` wymusza w planie minimalną liczbę posiłków z Cookidoo; wymiana posiłku z Cookidoo szuka zamiennika z Cookidoo, żeby nie schodzić poniżej tego minimum. Hasło zostaje w opcjach add-onu, w `/data` zapisywany jest token logowania (trafia do kopii zapasowych HA). Po odrzuceniu hasła Katalog pokazuje komunikat, a kolejna próba następuje następnego dnia albo po restarcie add-onu; chwilowa niedostępność Cookidoo nie blokuje logowania. Po usunięciu loginu z opcji add-on kasuje zapisany token przy starcie (po samej zmianie hasła token zostaje).

Zapis planu do Cookidoo: po „Zatwierdź” przepisy z Cookidoo trafiają do kalendarza „Mój tydzień” w dniu gotowania (od dziś), a składniki do kupienia (także bez ceny, bez „pewnie masz”) jako dodatkowe pozycje listy zakupów „<nazwa> — <ilość>”. Add-on usuwa i aktualizuje wyłącznie to, co sam zapisał; wpisy dodane ręcznie i przeszłe dni kalendarza zostają. Zapis następuje tylko po „Zatwierdź”, „Cofnij” i „Wyślij ponownie”; po wygenerowaniu lub wymianie nic nie jest wysyłane, a ekran Plan pokazuje baner. Przy ponownej wysyłce pozycje Diety są usuwane i dodawane od nowa, więc odhaczenia na liście Cookidoo znikają. Po zmianie konta w opcjach wpisy zapisane na poprzednim koncie zostają na nim. Wysyłka działa w tle (odśwież stronę), błąd widać na ekranie Plan. Działa po podaniu loginu Cookidoo.

## Plan, Dziś i Bilans
„Plan” układa tydzień (sesje gotowania na kilka dni) i po zatwierdzeniu go zamraża. „Dziś” pozwala odhaczyć posiłek osoby (zjedzone, pominięte, zamiennik z własną nazwą i kcal) w oknie dziś i 7 dni wstecz; brak odhaczenia = „bez odpowiedzi” i nie liczy się do bilansu. „Bilans” sumuje kcal i makro dnia i tygodnia na osobę oraz pokazuje zostałe porcje sesji wielodniowych.
### Własne posiłki i przekąski
W Profilach zaznacz posiłki, które osoba przygotowuje sama. W „Dziś” wpisujesz je (i przekąski) ze składników; można zapisać szablon albo opisać posiłek tekstem. Wartości na 100 g i szablony są wspólne dla obu osób, a szablon o tej samej nazwie zostaje nadpisany. „Zapisz też dla” zastępuje wpis drugiej osoby w tym posiłku.

Co wychodzi na zewnątrz: nazwy nowych składników trafiają do Open Food Facts i (gdy skonfigurowany) do LLM, a „Opisz posiłek” wysyła cały opis do LLM. Nowe składniki wyszukiwane są w trakcie ładowania strony, więc przy wielu naraz potrwa to dłużej.

Baza w wersji 7 nie jest czytelna dla 0.2.0 ani starszych — nie wracaj do starszej wersji bez kopii `/data`.

### Garmin
W profilu osoby, w sekcji „Konto Garmin”, wklej klucz z connect.garmin.com → Ustawienia → Personal API Token (ważny od 30 dni do roku). Add-on co godzinę pobiera dzienne kalorie (spoczynkowe, aktywne, razem), kroki i minuty aktywności. Gdy z ostatnich 14 dni co najmniej 10 jest pełnych, TDEE to ich średnia (można to wyłączyć). Dzień jest pełny, gdy dane z zegarka sięgają północy. Klucz i token zostają w bazie w `/data` (także w kopiach zapasowych HA). „Rozłącz” usuwa klucz, zapisane dni zostają. Każda osoba podaje własny klucz.

Encja `sensor.dieta_last_ok` („Ostatni udany import”) pokazuje, kiedy ostatnio wszystkie połączone konta Garmin zsynchronizowały się bez błędu; atrybut `last_error` podaje, która osoba zawiodła. Wymaga brokera MQTT w Home Assistant (integracja MQTT), bo add-on publikuje ją przez MQTT Discovery. Sukcesem jest co najmniej jedno połączone konto i brak błędów na pozostałych.

### Waga i skład ciała
Waga i skład ciała przychodzą z add-onu Weight Sync (encje `sensor.weight_sync_p1_*` i `…_p2_*`; osoba 1 i 2 odpowiadają osobom w Diecie). Dieta czyta ostatnie ważenie co 15 minut (z kilku ważeń pobranych naraz trafia tylko najnowsze), więc bez Weight Sync zostaje ręczny wpis wagi, który zawsze wygrywa z importem z tego samego dnia. Logowanie do Zepp i wysyłkę ważeń do Garmin Connect obsługuje Weight Sync; wcześniejsza historia pomiarów zostaje w Diecie.

## Lista i koszt
„Lista” buduje zakupy z zatwierdzonego planu: składniki sesji scalone, bez tych, które pewnie macie w domu (przycisk „Dodaj jednak”). Koszt planu to szacunek z cen płaconych na paragonach (mediana, zł/100 g) z podanym pokryciem — udziałem masy składników z ceną. Wymaga Zakupów 1.12.0 i zsynchronizowanych zakupów. Przy każdej pozycji plakietka źródła ceny (paragon, stary paragon, Biedronka, promocja „do <data>”, szacunek), „≈” przed kosztem szacunku, „—” bez ceny; pasek kosztu pokazuje podział pokrycia wg źródeł.

## Ceny: kaskada i katalog Frisco
Po odświeżeniu zakupów Dieta pobiera z Zakupów katalog cen Frisco (`/api/v1/catalog?source=frisco`) i mapuje produkty na składniki z przepisów. Nazwa produktu zbliżona do nazwy składnika = mapowanie automatyczne; luźne dopasowania ocenia AI (wymaga skonfigurowanego LLM) — wątpliwe czekają w kolejce. Z par „ten sam EAN na paragonie i we Frisco” liczony jest współczynnik cen. Mapowania wątpliwe czekają na ekranie „Do zatwierdzenia” (zatwierdź składnik albo „To nie ten składnik”).

Cena składnika w koszcie planu i na liście liczona jest kaskadą, pierwsze trafienie wygrywa: (1) paragon z ostatnich 30 dni (ostatnia cena, a gdy jest poniżej 0,8 × mediany — mediana), (2) cache cen Biedronki z Zakupów (`/api/v1/shelf`, nie starszy niż 7 dni; cena promocyjna tylko gdy promocja obejmuje tydzień planu i nie jest „tylko z kartą”), (3) starszy paragon (do 180 dni, mediana), (4) Frisco × współczynnik — przybliżenie. Katalog Frisco odświeża się samo raz na 7 dni (nocna pętla), przycisk odświeżenia zakupów pobiera go od razu. Cache Biedronki wypełnia się w Zakupach (ręcznie z ekranu „Półka”); Dieta tylko go czyta. Nocą Dieta zleca też odczyt cen Biedronki po EAN składników planu i katalogu (kolejka do 100 EAN, bez świeżych ≤7 dni i EAN „brak w Biedronce”); przycisk „Odśwież ceny planu” zleca tylko plan. Wyniki pojawiają się w Zakupach po kilku minutach; Dieta czyta je przy następnym pobraniu cache.
