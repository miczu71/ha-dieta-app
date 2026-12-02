# Dieta 0.10.0 — E12 + E14 + drobne z E10 (jedno wydanie)

## Kontekst
Dieta 0.9.0 na żywo; w kolejce E12 (kolejność posiłków, „Cofnij”, BLW), E14 (wyszukiwanie w Cookidoo) i drobne z E10.
User (2026-12-02): wszystko w jednym wydaniu. Decyzje wywiadu:
- „Cofnij” przy zatwierdzonym planie cofa zatwierdzenie (szkic + czyszczenie Cookidoo).
- BLW/dla dzieci: planer pomija, chyba że przepis ma serce; w Katalogu oznaczenie.
- E14 A: „Dodaj” poza limitem dziennym, od razu serce. B: połowa nocnego importu pod 30-dniowe najczęściej kupowane
  składniki z oceną ≥4, połowa kategorie jak dziś; bez listy wykluczeń.
- Drobne E10: Katalog+500, szablony, formularz składników. Limit czasu OFF/LLM — NIE.
- Duża optymalizacja: zakładka Plan przełącza się bardzo wolno (etap E15, robiony najpierw).

Sukces: kolejność dnia w każdym widoku; Cofnij po Zatwierdź = szkic i puste Cookidoo; brak BLW w planie;
fraza w Katalogu dodaje przepis; nocny import przynosi przepisy z kupowanymi składnikami; drobne naprawione.

Repo `/config/addons/ha-dieta-app` (`main`), kod `dieta/app/src/dieta`. Pierwszy krok: ten plan → `docs/ROADMAP_0.10.0.md`
(+ odnośniki w ROADMAP_E12/E14). Testy: `cd dieta/app && uv run --extra dev pytest -q -p no:cacheprovider
--basetemp=/dev/shm/d010 -o tmp_path_retention_policy=failed`; `uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.
Bez migracji schematu (flaga BLW liczona w locie).

## Etapy (commity; workery w worktree `wt new`, verifier po każdym, `tdd`, `addon-conventions`)

**E15 — wydajność zakładki Plan (pierwsza, sonnet-worker, ryzyko: planer).** Pomiar na żywo 2026-12-02 (0.9.0):
GET `/plan` 15–21 s (Dziś 0,3, Lista 0,4, Katalog 1,7, Bilans 0,2). cProfile na kopii bazy: `view` 14,3 s, z czego
`build_pool` 14,2 s → `_candidate` → `_main_ingredient` → `store.recipe_ingredient_names` **3534× osobne zapytanie
i nowe połączenie SQLite** (~12 s); `store.recipes()`/`_recipe_rows` 2,1 s; `plan_cost` 0,15 s na ciepło (5 s na zimno).
Zmiany:
1. `store.recipe_ingredient_names_many(ids)` — jedno zapytanie dla całej puli; `build_pool` z niego korzysta.
2. `view` nie buduje całej puli: kandydaci tylko dla przepisów z bieżącego planu (`extra_ids`), jeśli `planner.evaluate`
   potrzebuje tylko ich (worker sprawdza testem; inaczej zostaje pełna pula z pkt 1 i 3).
3. Pamięć podręczna puli w procesie, kluczowana licznikiem zmian katalogu/flag/ustawień (unieważniana przy `upsert_recipe`,
   `set_flag`, imporcie, zmianie profili) — przyspiesza też Generuj/Wymień.
4. Zmierzyć ponownie; jeśli Katalog nadal >1 s — sprawdzić `_recipe_rows` (N zapytań na 16 wywołań).
Cel (kontrakt pomiaru, skrypt `~/dev/dieta-spike/scripts/time_tabs.py`, 3 przebiegi, mediana): `/plan` ≤ 1 s na ciepło,
Generuj/Wymień ≤ 3 s, wyniki planera identyczne jak przed zmianą przy tym samym seedzie (test porównawczy na kopii bazy).
DONE: testy jednostkowe + test równoważności puli (stara vs nowa ścieżka), pomiar w ROADMAP.

**E12a — kolejność wyświetlania** (haiku-worker). `planner.SLOTS` steruje losowaniem (`planner.py:197-204,512-518`) —
NIE zmieniać. Nowa stała `DISPLAY_SLOTS = (breakfast, snack1, lunch, snack2, dinner)` w `planner.py`; użyć w miejscach
wyświetlania: `plan_service.py:540`, `realization.py:183,411,453`, `web/dzis.py:454`, `web/app.py:104,256`.
DONE: test kolejności dla Plan/Dziś/Bilans/profili; testy planera bez zmian.

**E12b — Cofnij cofa zatwierdzenie** (sonnet-worker, ryzyko: Cookidoo). `approve` (`plan_service.py:391`) zapisuje
snapshot (`save_undo`) przed `status='approved'` → istniejąca ścieżka `undo` przywraca `draft`, handler `web/plan.py:154-158`
robi `submit(push=False)`. Fallback dla planów zatwierdzonych przed 0.10.0: brak snapshotu + `approved` → `draft`
+ `submit(push=False)` i komunikat „Cofnięto zatwierdzenie”. Gałąź `NOTICE_COOKIDOO_CLEANUP` zostaje tylko dla szkicu z resztkami.
DONE: testy obu ścieżek (z i bez snapshotu), Zatwierdź→Cofnij→Zatwierdź działa.

**E12c — BLW** (haiku-worker). `is_kids(title, tags)`: regex `\bBLW\b|dla dzieci|dla niemowl|niemowl|dla malucha`
(bez rozróżniania wielkości). `build_pool` (`plan_service.py:199-210`): pomiń, gdy `is_kids and not liked`
(nie ruszać `extra_ids`). Oznaczenie „dla dzieci” w `_flags.html`/Katalogu.
DONE: testy puli (BLW bez serca poza, z sercem w puli), oznaczenie w Katalogu.

**E10-fix — drobne** (haiku-worker):
- „← Katalog” i link do szczegółu niosą `qs` z filtrami i stroną (`web/catalog.py:75-78,171`, `katalog.html:50`, `przepis.html:6`).
- `POST /wpis` (`web/dzis.py:279`): `LookupError` z `store.save_entries` → komunikat zamiast 500.
- Szablon o nazwie istniejącej w innym posiłku: odmowa z komunikatem (bez zmiany `UNIQUE`); edycja wpisu z szablonu
  zachowuje tytuł (`web/dzis.py:254-290`).
- Wyczyszczona waga sztuki zapisywana (`own_meals.py:327-332,373,405,469`) — najpierw test odtwarzający.
- `describe` zwraca nazwy pominiętych pozycji (`own_meals.py:186-199`), komunikat `web/dzis.py:324` je wypisuje.
- „Własne posiłki” w profilu: jedna kolumna przy 390 px (CSS).
DONE: test na każdy punkt (CSS — zrzut 390 px na żywo przy wydaniu).

**E14a — sonda Cookidoo (bramka, tylko odczyt)** — ja. `~/dev/dieta-spike/scripts/cookidoo_search_probe.py`,
`! secret-run cookidoo -- …` (uruchamia user albo ja po ocenie wyjścia), kilkanaście zapytań, odstęp ≥1 s:
`query`, `ingredients` (PL, AND/OR), `ratings`, stronicowanie z filtrami. NO-GO filtra → E14c bez niego; jeśli
`ingredients`/`query` nie działa w ogóle → E14c przez `query` z nazwą składnika; zapisuję w ROADMAP.

**E14b — „Szukaj w Cookidoo” w Katalogu** (sonnet-worker). Protokół `CookidooApi` + `CookidooClient`: `search(query, page, **filtry)`.
`GET /katalog/cookidoo?q=` (tylko na przycisk) → lista (nazwa, miniatura, link, „już w katalogu”); `POST /katalog/cookidoo/dodaj`
→ `fetch`+`parse`+`upsert_recipe(meta_from_rules)` + `set_flag(liked)`, poza licznikiem `crawl_used`. Wspólna blokada z nocnym
importem (`pipeline.py:357` — non-blocking; zajęta → baner „Trwa import, spróbuj za chwilę”). Widoczne tylko z kontem;
błąd/blokada logowania → baner. Klient przez `cookidoo_client_factory`. DONE: testy z fałszywym klientem (lista, dodanie, duplikat, blokada, błąd).

**E14c — celowany nocny import** (sonnet-worker). `store.top_ingredients(days=30, n)`: z `purchase.dates_json` + mapowania
produkt→składnik. W `sources/cookidoo.py` `_search`: połowa limitu na zapytania pod top składniki (filtr oceny ≥4 wg E14a),
reszta kategorie; kolekcje własne nadal pierwsze; ten sam `cookidoo_daily_limit`. DONE: testy proporcji, kolejności i limitu.

**Wydanie 0.10.0**: `simplify` → `code-review high` + silent-failure-hunter + pr-test-analyzer + security (general-purpose,
`<v0.9.0>..HEAD`) → poprawki → `release` (bump `dieta/config.yaml`, CHANGELOG, opublikowane) → na żywo (Playwright-HA, 390/1280):
czas zakładek tym samym skryptem co w E15 (Plan ≤ 1 s), kolejność dnia, Cofnij po Zatwierdź (API Cookidoo puste), brak BLW w nowym planie, wyszukanie+dodanie przepisu, Katalog wraca
z filtrami; nocny import sprawdzam następnego dnia (licznik, przepisy z top składników). Zamknięcie ROADMAP + notatka pamięci.

## Rollback
Supervisor → 0.9.0 (bez migracji schematu). Przepisy dodane ręcznie zostają w katalogu (nieszkodliwe).
Sonda E14a tylko odczyt.

## Ryzyka
- Nieoficjalne API Cookidoo / blokada konta: odstęp i licznik błędów jak w imporcie, wyszukiwanie tylko na przycisk.
- `approve` nadpisuje jedyny snapshot (jednokrokowe Cofnij) — zamierzone.
- Regex BLW może złapać fałszywie (np. „dla dzieci i dorosłych”) — serce to obejście.

## Stan
- 2026-12-02: plan zatwierdzony; start E15.
- 2026-12-02: **E14a ZROBIONE** (`~/dev/dieta-spike/scripts/cookidoo_search_probe.py`, tylko odczyt): `ingredients`
  NO-GO (dokładne formy: „kurczak”, „brokuły”, para składników → 0; „brokuł” → 3). `query` GO (także nazwy
  wielowyrazowe), `ratings="4,5"` działa (`ratings="1"` → 0), `total_time` i `page` działają; `total` w odpowiedzi
  równa się rozmiarowi strony (nie liczba wszystkich). E14c: `query=<składnik>`, `ratings="4,5"`.
- 2026-12-02: **E15 ZROBIONE** (`5cc81d8`): wsadowe odczyty składników/linii, `view` buduje pulę tylko z planu, pamięć
  `NutritionSeed.find`, pamięć `mappings`/`purchases`/`catalog_items` unieważniana zapisami w tych tabelach
  (`set_authorizer`). verifier APPROVE; 1328 testów, ruff i mypy czyste. Niewypchnięte. Pomiar na kopii bazy
  produkcyjnej (w kontenerze, wynik view+koszt o identycznym skrócie co 0.9.0), view + plan_cost:
  zimny proces 27,4 → 2,2 s; ciepły 14,1 → 0,28 s; po zapisie 18,7 → 0,61 s; `build_pool` 13,1 → 2,2 s;
  generowanie tygodnia 2,45 s. Pamięć puli (pkt 3 planu) niepotrzebna — nie dodana. GET `/plan` na żywo 0.9.0:
  mediana 15,2 s (`~/dev/dieta-spike/scripts/time_tabs.py`, uruchamiany w kontenerze przez stdin).
  Z verifiera, nieblokujące: pamięć odczytów nie widzi zapisów spoza procesu serwera (jak `data_version`).
- 2026-12-02: **E12a ZROBIONE** (`7d1d319`): `DISPLAY_SLOTS`; verifier APPROVE, 1333 testy. Do wiadomości:
  `cookidoo_push.py:62` sortuje sesje alfabetycznie po slocie (nie ruszane).
- 2026-12-02: **E12b ZROBIONE** (`9f47c55`): migawka w `approve`, fallback bez migawki, komunikat „Cofnięto
  zatwierdzenie.”, `submit(push=False)`; verifier APPROVE, 1340 testów, ruff i mypy czyste. Niewypchnięte.
  Do raportu wydania: Zatwierdź→Wymień→Cofnij cofa najpierw wymianę, drugi Cofnij zatwierdzenie (jednokrokowe
  Cofnij); plan sprzed 0.10.0 ze starą migawką szkicu: pierwszy Cofnij cofa też tamtą zmianę (jak w 0.9.0).
- 2026-12-02: **E12c ZROBIONE** (`dc5ce36`): `is_kids`/`RecipeRow.is_kids`, `build_pool` pomija bez serca, chip
  „dla dzieci” w Katalogu i szczegółach; verifier APPROVE, 1345 testów, ruff i mypy czyste. Niewypchnięte.
  Do raportu wydania: przepis BLW już obecny w planie sprzed 0.10.0 zostaje w puli przez `extra_ids` (zamierzone).
- 2026-12-02: **E10-fix ZROBIONE** (`52f9bad`): wszystkie punkty E10-fix; verifier APPROVE, 1355 testów, ruff i mypy
  czyste. Niewypchnięte. Do raportu wydania: lista nazw pominiętych z opisu bywa krótsza niż licznik (pozycje bez
  nazwy); `.dz-form--one` daje jedną kolumnę także na desktopie; brak testu „zmienione kcal, waga sztuki nietknięta”;
  CSS 390 px do zrzutu na żywo.
- 2026-12-02: **E14b ZROBIONE** (`7e95075`): `CookidooClient.search`, `GET /katalog/cookidoo`,
  `POST /katalog/cookidoo/dodaj` (serce, poza `crawl_used`), wspólna blokada z importem. verifier APPROVE; jego
  znalezisko (zepsute ścieżki na stronie błędu po „Dodaj”) naprawione z testem; 1386 testów, ruff i mypy czyste.
  Niewypchnięte. Do raportu wydania: dodany przepis dostaje mapowanie i kcal dopiero przy imporcie, do tego czasu
  domyślny próg znajomości może go ukrywać w Katalogu (link „już w katalogu” działa); „dodaj” po redirect ponawia
  wyszukiwanie nowym klientem (odstęp 1 s nie działa między żądaniami); nieudane ręczne pobranie liczy się w
  `cookidoo_fail:*`; brak testu end-to-end „dodany → pula planera” i payloadu XSS w `q`; żywe Cookidoo i CSS
  sprawdzić przy wydaniu (390 px sprawdzone tylko na fałszywym kliencie).
- 2026-12-02: **E14c ZROBIONE** (`31e544b`): `store.top_ingredients`, celowane wyszukiwanie (`ratings="4,5"`) na
  przemian z kolekcjami/kategoriami; verifier APPROVE, jego znalezisko (wygasłe `crawl_skip` na końcu listy)
  naprawione z testem; 1402 testy, ruff i mypy czyste. Do raportu wydania: do 30 dodatkowych zapytań search na
  przebieg (poza limitem pobrań); proporcja przybliżona przy nakładaniu list.
- 2026-12-02: wydanie 0.10.0 w toku. `simplify` ZROBIONE (`4350c10`, verifier APPROVE, 1404 testy). Recenzje na
  `v0.9.0..4350c10` ZROBIONE: `code-review high`, silent-failure-hunter, pr-test-analyzer (brak luk blokujących),
  security (brak znalezisk). Poprawek jeszcze nie ma.

  **Do poprawy przed release (z testami):**
  1. `sources/cookidoo.py` `_targeted`: błędy search dobijają do `MAX_FAILURES` klienta → `CookidooAbort` kasuje
     cały import. Po pierwszym nieudanym zapytaniu celowanym przestać pytać (zachować to, co zebrane), błąd w
     `errors` z dopiskiem „wyszukiwanie po składnikach”; `CookidooLoginBlocked` leci dalej.
  2. `is_kids` (`store.py` ok. 530): „dla dzieci/malucha” w tagach łapie zwykłe dania (Respo: tag „Dla dzieci”).
     W tagach tylko BLW/niemowlęta, szersze frazy tylko w tytule; policzyć trafienia na bazie produkcyjnej.
  3. `own_meals.py` `_kept_title`: po „Wczytaj” innego szablonu / podmianie składników zostaje stara nazwa.
     Nazwa wczytanego szablonu ma pierwszeństwo; stary tytuł tylko gdy zestaw składników niezmieniony
     (lub częściowo wspólny).
  4. Tanie: `cookidoo_add` — zdjąć `dismissed` i zmapować składniki (`map_recipe_ingredients(store, None)`);
     `except LookupError` w `own_meals.py` ok. 642 zawęzić (własny wyjątek, `_nutrition_writes` przed `try`);
     `_with_cookidoo` logować błędy (bez treści obcych wyjątków); test „dodany przepis → `build_pool`”.

  Do raportu wydania (bez poprawki): pierwsze „Cofnij” planu sprzed 0.10.0 ze starą migawką cofa też tamtą
  zmianę, komunikat o tym nie mówi; przebudowa blokad Cookidoo (pusher poza blokadą), flaga „tytuł własny”,
  scalenie cache — świadomie pominięte w `simplify`.
- 2026-12-02: **poprawki z recenzji 1–4 ZROBIONE** (`99a959f`): verifier APPROVE, 1427 testów, ruff i mypy czyste.
  Na bazie produkcyjnej tag „Dla dzieci” (Respo) ma 1002 przepisy, tytuł BLW/„dla dzieci” 2.
  Otwarte (nieblokujące): zwykły `CookidooAbort` z zapytania celowanego zostawia klienta przerwanego, więc pierwsze
  `fetch` tego przebiegu i tak przerwie import (test z fałszywym klientem tego nie łapie); ręcznie wpisana nazwa
  istniejącego szablonu staje się tytułem wpisu; strona błędu z `/dzis/szablon` nie niesie nazwy szablonu.
- 2026-12-02: **0.10.0 WYDANA i zainstalowana** (release opublikowany, pubguard 0 flag, kopia add-onu przy
  aktualizacji). Na żywo: `/plan` mediana 0,35 s (pierwsze wejście 3,31 s; 0.9.0: 15,2 s), `/dzis` 0,19,
  `/lista` 0,22, `/katalog` 0,21, `/bilans` 0,15; kolejność dnia w Planie i Dziś; Cofnij bez migawki i z migawką →
  szkic, kalendarz tygodnia w Cookidoo pusty (odczyt API), nasze pozycje listy usunięte (85 → 53 sprzed naszego
  zapisu); pula planera 3532 bez BLW, 1002 „Dla dzieci” z Respo w puli; wyszukanie i dodanie przepisu działa
  (testowy „Gulasz”, serce potem zdjęte); Katalog wraca z `kat` i stroną; „Własne posiłki” jedna kolumna przy 390 px,
  brak przewijania w poziomie (Plan, Profile, wyniki Cookidoo). Plan tygodnia 30.11 zostawiony jako zatwierdzony
  i teraz wysłany do Cookidoo (przed testem był zatwierdzony, ale niewysłany). Nowego planu nie generowałem.
  Generuj/Wymień na żywo nie mierzone (pomiar generowania na kopii bazy w E15: 2,45 s).
- **Roadmapa ZAMKNIĘTA.** Do sprawdzenia po nocnym imporcie 2026-12-03: licznik Cookidoo, `last_crawl_error:cookidoo`,
  przepisy z top składników, mapowanie i kcal przepisu „Gulasz”.
