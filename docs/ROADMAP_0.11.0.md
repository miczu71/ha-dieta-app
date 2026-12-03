# Dieta 0.11.0 — drobne błędy, „Dziś” jako start, historia Garmina, zapis ważeń do Garmina

## Kontekst
Po 0.10.0 zostały drobne błędy (część E10 naprawiona już w 0.10.0, sprawdzone w kodzie), a user chce:
start na „Dziś”, zwinięty formularz ręcznej wagi, historię danych z Garmina w Profilach i automatyczny zapis
ważeń z Zepp do Garmin Connect. Prośby „wiek z daty urodzenia” i „zmiana nazw osób w UI” są JUŻ zrobione
(`targets.py:69` `age_on`, `web/app.py:289` `POST /person/{id}/name`) — tylko odnotować w ROADMAP.md.

Repo: `/config/addons/ha-dieta-app` (gałąź `main`), kod `dieta/app/src/dieta/`, testy `dieta/app/tests/`
(pytest z `--basetemp=/dev/shm/...`, notatka `reference_dieta_pytest_ramdisk`), wersja w `dieta/config.yaml`.
Krok 0: skopiować ten plan do `docs/ROADMAP_0.11.0.md` (etapy, rollback, log).

## Ustalenia z wywiadu (2026-12-03)
- Zapis do Garmina: **automatyczny, nieoficjalny** (`garminconnect`, oficjalne API Personal tylko czyta).
  Zakres: waga + skład ciała (`add_body_composition`). Wysyłka: nowe ważenia + **jednorazowo ostatnie 90 dni**
  (z odstępami). Logowanie: formularz w karcie „Konto Garmin” (e-mail, hasło, MFA), hasło nie zapisywane,
  w `/data` tylko tokeny; wygaśnięcie → push z prośbą o ponowne logowanie. Sonda na koncie osoby 1 za zgodą.
- Historia Garmina: wykres 90 dni (spalone kcal, kroki) + zwinięta tabela 14 dni.
- Cookidoo: naprawiamy oba „świadomie zostawione” (różnicowa wysyłka, wspólna blokada).
- Menu: Dziś, Plan, Lista, Bilans, Co kupujemy, Katalog, Profile; `/` → Dziś; formularz wagi zawsze zwinięty.

Sukces: po aktualizacji panel otwiera „Dziś”; Profile pokazują wykres/tabelę Garmina; nowe ważenie z Zepp
pojawia się w Garmin Connect w ≤6 h, ostatnie 90 dni doładowane bez duplikatów; testy, ruff, mypy czyste.

## Etapy (commity na `main`, jedno wydanie 0.11.0 na końcu)

### E16a — drobne błędy + start „Dziś” (haiku-worker, jedna paczka)
- `sources/cookidoo.py:245-280` `_targeted`: `CookidooAbort` przerywa tylko celowaną część i nie zostawia
  klienta przerwanego dla zwykłego importu (świeży klient albo reset `_aborted`); test z fałszywym klientem,
  który rzuca abort w zapytaniu celowanym, a potem `fetch` ma się udać.
- `own_meals.py:523` `saved_template_name`: tytuł z szablonu tylko przy jawnym wczytaniu szablonu, nie przy
  ręcznie wpisanej nazwie; `web/dzis.py` `log_template` (~l.379-420): strona błędu przekazuje `template_name`.
- Limit łącznego czasu lookupu OFF/LLM w żądaniu (`nutrition_lookup.py` pętla ~l.338, deadline np. 20 s;
  reszta zostaje „do uzupełnienia” jak dziś przy braku danych).
- `web/app.py:237` `/` → redirect do `dzis` (względny, ingress); Profile pod nową trasą `/profile`
  (sprawdzić wszystkie linki/redirecty do `./` — grep `RedirectResponse` i `href="./"`/`root`).
  `web/templates/base.html:18-24` kolejność menu. `profiles.html:43` `<details>` bez `open`.
- DONE: nowe testy czerwone→zielone, cały pytest + ruff + mypy czyste. NIE RÓB: migracji, zmian w Cookidoo push.

### E16b — Cookidoo: różnicowa wysyłka + wspólna blokada (sonnet-worker, „ryzyko”)
- `cookidoo_push.py:203-283` `_sync`: porównaj obecne nasze pozycje z docelowymi — usuń tylko zbędne,
  dodaj tylko brakujące; odhaczone zostają. Kalendarz bez zmian w zachowaniu.
- Blokady (decyzja usera 2026-12-03, zmienia pierwotny zapis): `import_lock` (`pipeline.py:360`,
  `web/app.py:187`) obejmuje wszystko, co gada z Cookidoo — import, wyszukiwanie i wysyłkę planu (czeka w tle).
  Zapisy planu (`web/plan.py`) dostają własny `plan_lock` i działają także w trakcie importu.
- DONE: testy różnicy (odhaczona pozycja zostaje, zbędna znika, brakująca dochodzi) i testu blokady.

### E16c — historia Garmina w Profilach (haiku-worker)
- `store.py` zapytanie `activity_days(person_id, since)` (jeśli brak, obok `store.py:1144-1183`);
  `web/chart.py` `activity_chart(rows)` wzorem `body_chart` (`chart.py:54`): kcal spalone (pełne dni) + kroki,
  90 dni, dzień niepełny wyróżniony; `_garmin.html` wykres + `<details>` z tabelą 14 dni
  (dzień, kcal, aktywne, kroki, pełny/niepełny). Render 390 px bez poziomego przewijania.

### E16d — sonda zapisu (ja, `~/dev/garmin-spike/write_probe.py`) — BRAMKA
1. `pip download --only-binary=:all: --platform musllinux_1_2_x86_64 --python-version 3.12 garminconnect==0.3.21`
   (czy `curl_cffi` ma koło na Alpine; inaczej plan B: zmiana bazy obrazu — wtedy stop i pytanie).
2. Logowanie osoby 1: user uruchamia `! secret-run garmin-login -- python3 write_probe.py login` (e-mail/hasło
   w nowym sekrecie przez skrypt `set_…_secret.sh`, MFA z klawiatury); tokeny do `.state/`.
3. `add_body_composition` z ostatnim ważeniem osoby 1 (dziś, znacznik czasu testowy), odczyt `get_body_composition`
   dla dnia, potem `delete_weigh_ins` → sprawdzić, że zniknęło. Zapisać: format znacznika czasu, strefa,
   jednostki, czy ponowne wysłanie tego samego ts tworzy duplikat (wpływa na deduplikację).
- Logowanie albo zapis padnie (Cloudflare/427/429) → STOP, raport do usera, E16e nie startuje.

### E16e — zapis ważeń do Garmina (sonnet-worker, „ryzyko”: migracja, sekrety)
- Zależność `garminconnect==0.3.21` (przypięta biblioteka, nie obraz) w `pyproject.toml`/`requirements.txt`.
- Migracja v15: `garmin_write_account(person_id, tokens_json, status, last_error, linked_ts, backfill_done)`,
  `garmin_weight_push(person_id, ts, pushed_ts, PRIMARY KEY(person_id, ts))`.
- `garmin_write.py`: login dwuetapowy (`return_on_mfa` → stan w pamięci procesu z TTL 10 min, `resume_login`),
  zapis tokenów, push pomiarów `body_measurement` (source zepp) bez wpisu w `garmin_weight_push`;
  po połączeniu backfill 90 dni z odstępem (np. 10 s) i stop na 429/427 z ponowieniem przy kolejnym syncu.
- Wywołanie po `zepp_sync.run_once` (`zepp_sync.py:20`); błąd autoryzacji → status `relogin` + push
  (wzorzec `garmin_reconnect_pushed` z meta). Sekrety nigdy w logach/odpowiedziach (testy wycieku jak E13).
- UI `_garmin.html`: „Zapis ważeń do Garmina” — formularz e-mail/hasło → pole MFA → stan (ostatni push,
  liczba wysłanych, błąd, „Odłącz” = usuń tokeny).
- DONE: testy z fałszywym klientem (dedup, backfill z limitem, 429, relogin, brak wycieku), cały pytest, ruff, mypy.

### E16-release
`simplify` → `code-review` (repo + `894eb20..HEAD`) ‖ silent-failure-hunter ‖ pr-test-analyzer ‖ security
(general-purpose) → poprawki → `release` 0.11.0 (bump `dieta/config.yaml`, CHANGELOG, opublikowany release)
→ aktualizacja przez Supervisor → weryfikacja na żywo → ROADMAP zamknięta, notatka pamięci.

## Weryfikacja na żywo (po 0.11.0)
- Ingress (Playwright-HA, 390 px i desktop): otwiera się „Dziś”, menu w nowej kolejności, Profile pod `/profile`,
  formularz wagi zwinięty, wykres+tabela Garmina, konsola bez błędów.
- Osoba 1 łączy zapis do Garmina w UI (MFA) → w bazie `garmin_weight_push` = liczba pomiarów z 90 dni;
  Garmin Connect (odczyt `garminconnect` w sondzie) pokazuje te ważenia bez duplikatów.
- Cookidoo: „Wyślij ponownie” nie zdejmuje odhaczonej pozycji (sprawdzenie z userem w aplikacji).
- Nocny import 04.12: `last_crawl_error:cookidoo` pusty, licznik > 0.

## Rollback
Kod: `git revert` commitów etapu; wydanie: reinstalacja 0.10.0 z kopii add-onu (Supervisor robi kopię przy
aktualizacji). Migracja v15 tylko dodaje tabele — 0.10.0 je ignoruje, ale downgrade v15→v14 niesprawdzony:
przed aktualizacją kopia `dieta.db.pre-v15`. Zapis do Garmina: „Odłącz” w UI + unieważnienie tokenów w
ustawieniach Garmin Connect; wysłane ważenia usuwalne w Connect.

## Wykonawca E16a (kontrakt)

Ścieżki względem `dieta/app/`. Testy (z `dieta/app`):
`uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/e16a-$$ -o tmp_path_retention_policy=failed`,
potem `uv run --extra dev ruff check . && uv run --extra dev ruff format --check . && uv run --extra dev mypy`;
po biegu usuń katalog z `/dev/shm`. TDD: najpierw test czerwony.

1. `src/dieta/sources/cookidoo.py` (`_targeted`, `_call`/`_abort` w kliencie `src/dieta/cookidoo.py`):
   zwykły `CookidooAbort` z zapytania celowanego nie może zostawić klienta przerwanego — kolejne `fetch`
   przebiegu ma się udać. `CookidooLoginBlocked` bez zmian. Seam testu: fałszywy klient/transport, w którym
   `search` z `ratings` rzuca abort, a potem `details` działa (zadbaj, by fałszywy klient odtwarzał stan
   „przerwany” jak prawdziwy — test ma być czerwony przed poprawką).
2. `src/dieta/web/dzis.py` + `src/dieta/web/templates/wpis.html`: tytuł wpisu bierze nazwę szablonu tylko
   po jawnym „Wczytaj” (albo po „Zapisz jako szablon”). Dodaj ukryte pole `wczytany_szablon` (ustawiane przy GET
   `?szablon=`, po zapisie szablonu, i przenoszone przez kolejne POST-y); tytuł = `om.saved_template_name(store,
   wczytany)` tylko, gdy `clean_name(wczytany)` i `clean_name(nazwa_szablonu)` są równe bez względu na wielkość
   liter. Ręcznie wpisana nazwa istniejącego szablonu → tytuł automatyczny jak bez szablonu.
3. `src/dieta/web/dzis.py` `log_template` (`POST /dzis/szablon`): komunikat błędu zawiera nazwę szablonu
   („Nic nie zapisano (szablon „X”). …”). `template_name` dalej NIE jest przekazywane (komentarz zostaje).
4. `src/dieta/own_meals.py` `default_filler` / `src/dieta/nutrition_lookup.py` `fill_ingredient_nutrition`:
   limit czasu w ścieżce żądania — nowy opcjonalny parametr `deadline_s` (None = bez limitu, nocny przebieg bez
   zmian); po przekroczeniu (zegar wstrzykiwalny, `time.monotonic`) pozostałe składniki pomijają OFF i idą do LLM.
   W `default_filler`: `deadline_s=20`, timeout LLM dla wartości składników 30 s (opisu posiłku nie ruszaj).
5. `src/dieta/web/app.py`: `GET /` → `RedirectResponse("dzis", 303)`; strona Profili pod `GET /profile` (ta sama
   funkcja, query bez zmian). Wszystkie przekierowania i linki prowadzące dziś na Profile przenieś na `profile`:
   `_back` w app.py (`"../" * up + "profile?..."`), `web/account.py` `redirect` (`../../profile?...`),
   `templates/dzis.html`, `plan.html`, `bilans.html` (`href="./"`), `base.html` link Profile. Sprawdź grepem
   inne miejsca (np. testy, `push.py`). Względne adresy muszą działać pod prefiksem Ingress (bez wiodącego `/`).
6. `templates/base.html` menu w kolejności: Dziś, Plan, Lista, Bilans, Co kupujemy, Katalog, Profile.
   `templates/profiles.html` (~l.43): formularz ręcznej wagi `<details>` zawsze bez `open`.

DONE: testy pkt 1–6 czerwone→zielone (istniejące testy używające `/` jako Profili przenieś na `/profile`),
cały pytest + ruff check + ruff format --check + mypy czyste; raport z liczbą testów.
NIE RÓB: migracji, zmian w `cookidoo_push.py`, `config.yaml`/wersji, CHANGELOG, commitów.

## Wykonawca E16b (kontrakt)

Ścieżki względem `dieta/app/`. Testy jak w kontrakcie E16a (basetemp `/dev/shm/e16b-$$`). TDD.

1. `src/dieta/cookidoo_push.py` `_sync`: pozycje listy różnicowo. Jeden odczyt `client.items()` (po `_adopt`):
   nasze wiersze `item` (z `_removable`), których pozycji już nie ma w chmurze → kasuj tylko wiersz; obecne
   dopasuj po nazwie z chmury do docelowych `names` (z krotnością, `Counter`) → dopasowane zostają (pozycja
   i wiersz nietknięte, więc odhaczenie przeżywa); niedopasowane nasze → usuń (wiersz znika po udanym
   usunięciu); brakujące docelowe → dodaj (z mechanizmem `PENDING_PREFIX` jak dziś; `before` = pozycje obecne
   po usunięciu). `push=False`, plan niezatwierdzony i miniony tydzień: cel pusty, więc usuwane wszystkie nasze.
   Cudze pozycje (bez naszego wiersza) nigdy nie są usuwane ani liczone jako nasze. Kalendarz: zachowanie bez
   zmian (usuń nasze od dziś, dodaj aktualne). Zaktualizuj docstringi.
2. `CookidooPusher.__init__`: nowy parametr `cloud_lock: threading.Lock | None = None` (None = własny).
   `sync` trzyma kolejno `self._lock` (jeden sync naraz), potem `cloud_lock` (blokująco), przez całą pracę
   z Cookidoo i zapis meta. Opisz w komentarzu kolejność i brak zakleszczenia (import i katalog biorą tylko
   `cloud_lock`). Stan „sending” obejmuje czekanie (już tak jest przez `submit`).
3. `src/dieta/web/app.py`: pusher dostaje `cloud_lock=import_lock`.
4. `src/dieta/web/catalog.py`: `BUSY_MESSAGE` = „Trwa import albo wysyłka do Cookidoo, spróbuj za chwilę.”;
   sprawdź grepem inne miejsca, które mówią „Trwa import” przy tej blokadzie (np. dodawanie przepisu).
5. `src/dieta/web/plan.py`: jeden `plan_lock = threading.Lock()` w `make_plan_router`, wokół sprawdzenia i zapisu
   planu w `generate`, `approve`, `swap`, `undo` (w `undo` także odczyt `approved(week)`). Zadania w tle
   (push) uruchamiają się poza blokadą. `resend` nie pisze planu.

Testy: odhaczona (niezmieniona) pozycja zachowuje id przy ponownym syncu; zbędna znika; brakująca dochodzi;
dwie jednakowe nazwy / zmniejszona krotność; cudza pozycja o tej samej nazwie zostaje; `sync` czeka, gdy
`cloud_lock` jest zajęty, i kończy po zwolnieniu; `create_app` daje pusherowi tę samą blokadę co importowi
(wyszukiwanie w katalogu w trakcie wysyłki → komunikat zajętości); dwa równoległe `POST /plan/generuj` na
pusty tydzień nie kończą się 500 (test czerwony bez `plan_lock`); zapis planu działa przy zajętym `import_lock`.

DONE: testy czerwone→zielone, cały pytest + ruff check + ruff format --check + mypy czyste; raport z liczbą testów.
NIE RÓB: migracji, zmian w `sources/cookidoo.py`, `cookidoo.py`, `config.yaml`/wersji, CHANGELOG, commitów.

## Log
- 2026-12-03: **E16a ZROBIONE** (`5aed601`): haiku-worker urwał się na limicie tur, dokończył sonnet-worker;
  verifier APPROVE, 1439 testów, ruff i mypy czyste. Niewypchnięte. Prośby „wiek z daty urodzenia” i „nazwy osób
  w UI” były już w kodzie. Naprawione już wcześniej (0.10.0): 500 po usuniętej przekąsce, wyczyszczona waga
  sztuki, szablon z innego slotu.
- 2026-12-03: **E16d bramka ZALICZONA** (`~/dev/garmin-spike/write_probe.py`, venv `.venv`, tokeny w `.state/`,
  `garminconnect==0.3.21`, koła musllinux dla amd64 i aarch64 są). Logowanie z MFA przeszło; `add_body_composition`
  przyjęte (sourceType `INDEX_SCALE`; odczyt: weight/muscleMass w g, boneMass w g, bodyFat/bodyWater w %,
  visceralFat); drugie wysłanie z tym samym czasem NIE tworzy duplikatu; usuwanie po `samplePk` działa, po sondzie
  0 wpisów jak przed. `date` w odczycie = czas lokalny, `timestampGMT` poprawny; w E16e podawać czas ze strefą.
  Logowanie dwuetapowe działa między procesami: stan z `return_on_mfa` zapisany jako JSON → `resume_login`.

## Dopisane do E16c: „mięśnie” z Zepp to kilogramy
`muscle_pct` w `body_measurement` (z `muscleRate`) to masa mięśni w kg, nie % (sprawdzone na pomiarze:
waga − tłuszcz − kości = wartość), a wykres składu ciała podpisuje ją jako %. W E16c: przejrzeć wszystkie użycia
`muscle_pct`; wykres pokazuje mięśnie % = kg / waga (albo osobno w kg, jeśli skala by się zlewała), podpis zgodny
z danymi; bez migracji (nazwa kolumny zostaje, komentarz w kodzie). W E16e do Garmina `muscle_mass` = ta wartość
wprost (kg), `bone_mass` = `bone_kg`, `percent_hydration` = `water_pct`, `visceral_fat_rating` = `visceral`,
`basal_met` = `bmr_kcal`, `bmi`, `metabolic_age`.
- 2026-12-03: **E16b ZROBIONE** (`8c6b1aa`): sonnet-worker, verifier APPROVE; pełny pytest 1451 passed, ruff i mypy
  czyste. Dopasowanie pozycji po dokładnej nazwie z chmury — **na żywo sprawdzić**, że Cookidoo nie zmienia nazw
  i że `get_additional_items` zwraca odhaczone (inaczej odhaczenia nadal znikną). Do recenzji wydania: czekający
  push zajmuje wątek puli Starlette; `test_web_cookidoo.py` importuje z innego modułu testów.

## Wykonawca E16c (kontrakt)

Ścieżki względem `dieta/app/`. Testy jak w kontrakcie E16a (basetemp `/dev/shm/e16c-$$`). TDD.

1. Dane: `store.activity_days(person_id, start, end)` już istnieje — nie dodawaj zapytania. `web/app.py`
   `Card`/`build_card`: `activity_chart: str` z ostatnich 90 dni (dziś włącznie) i `activity_rows` — ostatnie
   14 dni z danymi, od najnowszego.
2. `web/chart.py` `activity_chart(rows: list[ActivityDay]) -> str`: dwa osobne wykresy słupkowe SVG (bez
   dwóch osi na jednym): spalone kcal (`burned_kcal`; dni bez danych pominięte) i kroki (`steps` not None
   i `wellness`). Oś X po dacie (luki zostają lukami), oś Y od 0, podpisy max/0 i skrajne daty jak w
   `weight_chart`, `role="img"` + `aria-label`. Dzień `complete=False` ma słupki z inną klasą CSS
   (wyróżnienie w `static/*.css`, zmiennymi motywu). Każdy wykres ma krótki podpis HTML (co pokazuje,
   że wyróżniony = dzień niepełny). Brak danych → pusty ciąg; seria bez danych → tylko drugi wykres.
3. `templates/_garmin.html`: przed `<details>` „Konto Garmin” (widoczne bez rozwijania, tylko gdy są dane,
   niezależnie od stanu połączenia) wykresy i zwinięty `<details class="dz-details">` „Ostatnie 14 dni”
   z `table.dz-table`: Dzień, Spalone kcal, Aktywne, Kroki, Stan (pełny/niepełny). Brak wartości jak w
   istniejącej tabeli pomiarów (`f1`/myślnik, kcal i kroki jako liczby całkowite). Bez poziomego
   przewijania przy 390 px.
4. „Mięśnie” z Zepp to kilogramy: `body_measurement.muscle_pct` (z `muscleRate`) przechowuje masę mięśni
   w kg. Bez migracji i bez zmiany nazwy kolumny/pola; dodaj komentarz przy schemacie, w `BodyRow`
   i w `body.py`. `web/chart.py` `body_chart`: mięśnie % = kg / `weight_kg` * 100 z tego samego pomiaru
   (pomiar bez wagi lub z wagą ≤ 0 nie daje punktu mięśni). Tabela w `profiles.html` (~l.89-95): kolumna
   „Mięśnie %” pokazuje wyliczony %, w nawiasie kg = wartość z bazy; bez wagi sam „— (X kg)”. Popraw
   istniejący test/dane testowe, jeśli zakładały procenty. Sprawdź grepem inne użycia `muscle`.

DONE: testy czerwone→zielone (wykres: pusty, dzień niepełny wyróżniony, dzień bez zegarka pominięty,
90-dniowe okno; strona `/profile` z danymi i bez; tabela max 14 wierszy; mięśnie kg→% w wykresie i tabeli),
cały pytest + ruff check + ruff format --check + mypy czyste; raport z liczbą testów.
NIE RÓB: migracji, zmian w Cookidoo, `config.yaml`/wersji, CHANGELOG, commitów.

## Log (ciąg dalszy)
- 2026-12-03: **E16c ZROBIONE** (`8fe08ee`): sonnet-worker + nagłówek „Aktywność (Garmin)”, verifier APPROVE;
  pełny pytest 1464 passed, ruff i mypy czyste; render 390 px bez przewijania. Mięśnie: kg z bazy → % wagi
  (`BodyRow.muscle_share_pct`). Niewypchnięte.
