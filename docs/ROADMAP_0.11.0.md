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

## Wykonawca E16e (kontrakt)

Ścieżki względem `dieta/app/`, chyba że podano inaczej. Testy jak w kontrakcie E16a (basetemp stały
`/dev/shm/e16e`, katalogów nie kasuj). TDD. Biblioteka do czytania:
`/home/claude/dev/garmin-spike/.venv/lib/python3.12/site-packages/garminconnect` (0.3.21); wzorzec wywołań:
`/home/claude/dev/garmin-spike/write_probe.py`. Żadnych prawdziwych połączeń z Garminem.

1. Zależność: `garminconnect==0.3.21` w `pyproject.toml` i `../requirements.txt`; `uv lock`.
2. `store.py`: migracja **v16** (v15 to E13c), `BACKUP_BEFORE_VERSIONS` + 16. Tylko nowe tabele:
   `garmin_write_account(person_id PK CHECK IN (1,2), tokens_json TEXT NOT NULL, status 'linked'|'relogin',
   last_error TEXT, linked_ts INTEGER NOT NULL, last_push_ts INTEGER, backfill_done INTEGER NOT NULL DEFAULT 0)`,
   `garmin_weight_push(person_id, ts, pushed_ts, PRIMARY KEY(person_id, ts))`. Metody Store w stylu sekcji Garmin.
   Odłączenie kasuje konto i wiersze `garmin_weight_push` tej osoby (ponowne wysłanie tego samego czasu nie
   duplikuje w Garminie).
3. `garmin_write_client.py`: cienki adapter nad biblioteką za `Protocol` (wstrzykiwalny w serwisie), własne
   wyjątki `AuthFailed`, `RateLimited`, `WriteError`.
   - Logowanie: `Garmin(email, password, return_on_mfa=True).login()`; `("needs_mfa", state)` → trzymamy tę
     instancję i `state`; kod: `resume_login(state, code)`. Tokeny: `api.client.dumps()`.
   - Wysyłka: `api = Garmin(); api.client.loads(tokens_json)` — NIE `api.login(tokens)` (błąd sieci przy
     odświeżaniu wygląda tam jak złe dane logowania i robi dodatkowe zapytania o profil). Potem
     `add_body_composition(iso_ze_strefą, weight=..., ...)`.
   - Mapowanie błędów: `GarminConnectAuthenticationError` albo `exc.response.status_code` 401/403 → `AuthFailed`;
     `GarminConnectTooManyRequestsError` albo status 429/427 → `RateLimited`; wszystko inne (także surowe wyjątki
     `requests`) → `WriteError`. Odpowiedź z niepustym `detailedImportResult.failures` → `WriteError`.
     Komunikaty wyjątków i logi: tylko typ i status, nigdy `str(exc)` z biblioteki, e-mail, hasło, tokeny, stan MFA.
4. `garmin_write.py`: serwis.
   - `login(pid, email, password)` → kody `w_ok` | `w_mfa` | `w_bad_login` | `w_rate` | `w_error`;
     `mfa(pid, code)` → `w_ok` | `w_bad_code` (stan zostaje, można ponowić) | `w_expired` | `w_rate` | `w_error`.
     Stan MFA tylko w pamięci procesu, TTL 10 min (zegar wstrzykiwalny). Hasło i e-mail nigdzie nie zapisywane.
     Udane logowanie: zapis konta `linked`, `linked_ts=now` (przy ponownym logowaniu po `relogin` `linked_ts`
     zostaje), czyszczenie meta o wysłanym pushu.
   - `push_pending(pid)`: pomiary `body_measurement` z `source='zepp'`, `weight_kg` > 0,
     `ts >= linked_ts - 90 dni`, bez wiersza w `garmin_weight_push`, od najstarszego. Odstęp 10 s między
     wysyłkami (`sleep` wstrzykiwalny). Po każdej udanej: wiersz push, zapis aktualnych tokenów (refresh token
     rotuje), `last_push_ts`. `RateLimited` → stop, status zostaje `linked`, `last_error`; `AuthFailed` → stop,
     status `relogin`; `WriteError` → stop, `last_error` (ponowienie przy kolejnym przebiegu). Pełne przejście
     kolejki → `backfill_done=1`, `last_error=NULL`. Jeden przebieg naraz w procesie (zajęty → wynik „busy”);
     przed każdym zapisem sprawdź, czy konto nie zostało odłączone/podmienione (wzorzec `_Detached`
     z `garmin_service.py`).
   - Pola: `weight=weight_kg`, `percent_fat=fat_pct`, `percent_hydration=water_pct`, `bone_mass=bone_kg`,
     `muscle_mass=muscle_pct` (to kg), `visceral_fat_rating=visceral`, `basal_met=bmr_kcal`, `bmi`,
     `metabolic_age`; `None` zostaje `None`. Czas: `datetime.fromtimestamp(ts).astimezone().isoformat()`.
5. Wywołanie w tle: w pętli `zepp_sync` po `run_once` Zeppa `push_pending` dla obu osób (błąd jednego nie
   przerywa drugiego ani pętli Zepp); `status='relogin'` → jeden push przez `settings.push_notify`
   („Zaloguj ponownie zapis do Garmina — <imię>”), flaga w meta, wzorzec `zepp_sync.run_once`. Po udanym
   logowaniu/MFA i po przycisku „Wyślij teraz” wysyłka startuje w tle (nie blokuje żądania; backfill trwa
   kilkanaście minut); jej `relogin` też daje push. Zadanie/wątek w tle nie może zginąć po cichu (log typu błędu).
6. Web: trasy `POST /garmin-zapis/{person_id}/login|mfa|wyslij|odlacz` (dwa segmenty przed akcją, żeby
   `account.redirect("garmin", ...)` trafiał pod Ingress na `profile`), banery z kodami `w_*` w `web/garmin.py`.
   `_garmin.html`: osobne `<details class="dz-details">` „Zapis ważeń do Garmina” (otwarte przy banerze `w_*`,
   MFA w toku albo `relogin`): formularz e-mail/hasło (z notką, że hasło nie jest zapisywane) → pole kodu MFA →
   stan: ostatnia wysyłka, liczba wysłanych, czekających, błąd, „Wyślij teraz”, „Odłącz”. Widok bez tokenów.
   Baner `w_*` nie otwiera sekcji „Konto Garmin” i odwrotnie. `DOCS.md` (add-on): krótki akapit o zapisie.

Testy (fałszywy klient/biblioteka): dedup (drugi przebieg nic nie wysyła), okno 90 dni i źródło `manual`
pomijane, odstęp między wysyłkami, 429 w środku kolejki i wznowienie, auth → `relogin` + jeden push, MFA: zły kod
i ponowienie, wygasły stan, odłączenie w trakcie wysyłki, mapowanie błędów adaptera, rotacja tokenów zapisana,
brak wycieku hasła/e-maila/tokenów/stanu MFA w HTML, adresach, logach i `last_error` (wzorzec
`test_secrets_never_leak`), migracja v15→v16 z kopią `.pre-v16`.

DONE: testy czerwone→zielone, cały pytest + ruff check + ruff format --check + mypy czyste; raport z liczbą testów.
NIE RÓB: zmian w Cookidoo, `config.yaml`/wersji, CHANGELOG, commitów, prawdziwego logowania do Garmina,
odczytu `~/.secrets` i `.state/`.

## Log (E16e)
- 2026-12-03: **E16e ZROBIONE** (`11c9b4c`): sonnet-worker, verifier APPROVE; po recenzji dopisane: start w tle
  czeka na trwającą wysyłkę (zamiast „busy”), pomiar odrzucony przez Garmina nie blokuje kolejki. Pełny pytest
  1555 passed, ruff i mypy czyste; próbny build obrazu (python 3.12 alpine) + import `curl_cffi`/`garminconnect` OK.
  Migracja to **v16** (kopia `dieta.db.pre-v16`). Niewypchnięte.
- Do recenzji wydania / raportu: biblioteka połyka błąd odświeżania tokenu (sieć/429 na diauth → możliwy fałszywy
  `relogin`); udana wysyłka bez zapisu wiersza → ponowne wysłanie (Garmin dedupuje po czasie, sonda E16d);
  błąd po przyjętym kodzie MFA wymaga logowania od nowa; błąd sieci przy MFA pokaże „zły kod”; `login()` czyta
  env `GARMINTOKENS` (w kontenerze nieustawione). Render 390 px sekcji zapisu niesprawdzony → weryfikacja na żywo.

## Log (wydanie)
- 2026-12-03: **0.11.0 WYDANA** (`9adcb20`, release opublikowany, CI zielone, 1571 testów). `simplify` (`d975787`)
  i poprawki z recenzji (`82f46f6`): odrzucony pomiar nie blokuje kolejki, nieudane odświeżenie tokenu to
  `relogin` tylko przy 400/401, logowanie bez tokenu DI to błąd, wysyłka planu wg ostatniego zlecenia, błędy tła
  w Profilach, reset po przerwanym wyszukiwaniu tylko dla serii zapytań (nie dla logowania).
- Na żywo: Supervisor 0.11.0, baza v16, kopia `dieta.db.pre-v16`; Ingress 390 px: start „Dziś”, menu w nowej
  kolejności, `/profile` bez poziomego przewijania, wykresy i tabela Garmina, formularz zapisu; konsola 0 błędów.

## Czeka (user / jutro)
- Osoba 1: logowanie zapisu do Garmina w Profilach (MFA) → `garmin_weight_push` = liczba ważeń Zepp z 90 dni
  (dziś 4), bez duplikatów w Garmin Connect.
- Cookidoo: „Wyślij ponownie” nie zdejmuje odhaczonej pozycji (nazwy i odhaczone na żywo).
- Nocny import 04.12: `last_crawl_error:cookidoo` pusty, licznik > 0. Nocny przebieg 03.12 (jeszcze 0.10.0)
  miał w logu serię `LLM: błąd paczki (URLError)` — sprawdzić, czy się powtarza.

## Świadomie zostawione (z recenzji)
- Trasy panelu nie sprawdzają, że klient to proxy Ingress (inny add-on w sieci hassio może wołać np.
  `/garmin-zapis/*`); dotyczy całej aplikacji sprzed 0.11.0.
- Czekająca wysyłka planu zajmuje wątek puli na czas importu; „Wyślij teraz” w trakcie wysyłki drugiej osoby
  prosi o ponowienie; błąd sieci przy kodzie MFA wygląda jak zły kod.

## Log (0.11.1)
- 2026-12-03: osoba 1 zalogowała zapis do Garmina: konto `linked`, 4/4 ważeń wysłanych, bez błędu.
- 2026-12-03: **0.11.1** — dymki na wykresach Garmina (CSS w SVG, bez JS) i aktywność nad ręcznym wpisem wagi.
