# ROADMAP E13 — Garmin Connect (Personal API) w bilansie kcal osoby 1

## Context
Dieta liczy dziś TDEE jako BMR (Mifflin/Katch) × PAL, a `/bilans` porównuje zjedzone z celem — nie wie, ile osoba faktycznie spaliła.
Osoba 1 nosi zegarek Garmin, który liczy kalorie spoczynkowe i aktywne. Od 21.10.2026 Garmin daje darmowe **Personal API**
(klucz z Garmin Connect web → Ustawienia → Personal API Token, ważny 30 d–1 rok; `POST …/personal-api-key/token` z
`Authorization: ApiKey <klucz>` → token Bearer 24 h, bez refresh, bez hasła/OTP). Endpoint:
`GET https://personal.connectapi.garmin.com/usersummary-service/v2/dailysummaries?startDate&endDate`
(oficjalny klient `github.com/garmin/connect-personal-api-python`). Nazwy pól kalorii niepotwierdzone (źródła: `totalKilocalories/
activeKilocalories/bmrKilocalories` albo `calories.burnedActive/burnedResting`) → spike na żywym koncie.

**Decyzje usera (2026-12-02):**
- Planowanie: TDEE = średnia z 14 dni Garmina (zamiast BMR×PAL), gdy dość danych. Bilans dnia: zjedzone vs spalone
  (dzień zamknięty pełny, dziś cząstkowy).
- Klucz wklejany w sekcji „Konto Garmin” profilu osoby (jak Zepp), zapis w SQLite; per osoba.
- Zakres: kalorie (spoczynkowe, aktywne, suma) + kroki/minuty aktywności informacyjnie.

Repo: `/config/addons/ha-dieta-app` (gałąź `main`, worktree przez `wt`), roadmapa `docs/ROADMAP_E13.md`
(E12 zostaje w kolejce, niezależna). Wydanie: Dieta **0.9.0**. Imiona nie trafiają do repo (hook) — „osoba 1”.

## Etapy

**E13a — spike (bez kodu add-onu).** User tworzy klucz i zapisuje go w `~/.secrets/garmin.env` (`GARMIN_API_KEY`).
Skrypt `~/dev/garmin-spike/probe.py` (stdlib) przez `! secret-run garmin -- python3 probe.py`: token → dailysummaries za 14 dni
i za dziś; wypisuje tylko nazwy kluczy JSON i wartości pól kcal/kroków/minut (bez tokenu, nagłówków, URL-i). Ustala: nazwy pól,
czy dziś jest cząstkowe, max zakres dat (próba 30/180 dni), kod błędu złego klucza, czy jest pole daty wygaśnięcia klucza.
Fixture JSON (zanonimizowany) → do testów. GO/NO-GO: brak pól kcal = stop.

**E13b — klient `dieta/app/src/dieta/garmin.py`.** Wzorzec `zepp.py`: stdlib, szew `http=` (`default_http` jedyna sieć),
błędy bez sekretów. `exchange_token(api_key)`, `daily_summaries(token, start, end)` → `list[GarminDay]`
(date, total_kcal, active_kcal, bmr_kcal, steps, active_minutes). Wyjątki `GarminAuthError` (401/403 = klucz zły/wygasły),
`GarminRateLimited` (429). Testy na fixture z E13a (`tests/test_garmin.py`).

**E13c — migracja v15** w `store.py` `_MIGRATIONS` (+ `BACKUP_BEFORE_VERSIONS` += 15; testy `len == 15`):
- `garmin_account(person_id PK, api_key, token, token_exp_ts, status 'linked'|'reconnect', last_sync_ts, last_error)` — dataclass `repr=False`.
- `activity_day(person_id, day, total_kcal, active_kcal, bmr_kcal, steps, active_minutes, complete, synced_ts, PK(person_id, day))`
  — upsert (dzień dzisiejszy nadpisywany, `complete=1` dla dni < dziś po synchronizacji po północy).

**E13d — serwis + sync.** `garmin_service.py` (podłącz/odłącz/sync teraz; walidacja klucza od razu wymianą na token) i
`garmin_sync.py` wg `zepp_sync.py`: co 1 h, pierwszy przebieg po 5 min; pobiera ostatnie 3 dni (domyka wczoraj), przy pierwszym
połączeniu 30 dni wstecz. Token z bazy do wygaśnięcia, potem nowa wymiana. `GarminAuthError` → status `reconnect` + push raz
(flaga w `meta`, jak Zepp). Start z `web/app.py` obok `zepp_sync.start()`.

**E13e — UI „Konto Garmin”.** `web/garmin.py` (trasy `/garmin/{pid}/connect|sync|disconnect`) + `templates/_garmin.html`
dołączone tam, gdzie `_zepp.html`: pole klucza (password), instrukcja gdzie go wygenerować, status, ostatnia synchronizacja,
liczba dni danych, ostrzeżenie „klucz do odnowienia” przy `reconnect`.

**E13f — TDEE z Garmina.** `targets.py` `person_targets`: gdy w ostatnich 14 zamkniętych dniach jest ≥ 10 z `complete=1`,
`tdee = round(mean(total_kcal))`, nowe pole `tdee_source='garmin'|'pal'` i `tdee_days`; inaczej PAL jak dziś. `kcal_override`
nadal wygrywa; `kcal_suggestion` (trend wagi) bez zmian. Planer (`plan_service.py:236`), push i bilans dostają to automatycznie
przez `person_targets`. Karta profilu: „TDEE: Garmin, średnia 14 dni (n dni)” obok „BMR: …”. Testy w `test_targets.py`.

**E13g — bilans dnia.** `realization.py` `PersonDayLog`/`PersonWeek`: `burned_kcal`, `burned_partial`, `steps`, `active_minutes`
z `activity_day`. `/dzis`: „Spalone wg Garmina: X kcal (do HH:MM)” + kroki/minuty, „zjedzone − spalone”. `/bilans`: kolumna
spalone i różnica dla dni zamkniętych; brak danych = „—”, nie zero. Osoba bez konta Garmin — widok jak dziś.

**Wydanie** (łańcuch z CLAUDE.md): `simplify` → `code-review` → `release` 0.9.0 → user podłącza klucz w profilu osoby 1 →
weryfikacja na żywo.

Wykonawcy: E13a ja; E13b–E13e `haiku-worker` (wg planów etapów), E13f–E13g `sonnet-worker` (logika celu, ryzyko) + `verifier`.
Po każdym etapie `stage-end`.

## Ryzyka
- Pola/zakres API inne niż w źródłach → E13a rozstrzyga przed kodem.
- Garmin zawyża kalorie aktywne → średnia 14 dni + istniejąca korekta wg trendu wagi; przełącznik powrotu do PAL w profilu
  (checkbox „Używaj TDEE z Garmina”, domyślnie wł.).
- Klucz wygasa (max rok) → status `reconnect` + push; data wygaśnięcia, jeśli API ją zwraca.
- Regulamin: tylko własne dane — każda osoba wkleja własny klucz, spełnione.

## Rollback
Wydanie poprzedniej wersji 0.8.0 przez Supervisor + przywrócenie `dieta.db.pre-v15` (kopia robiona automatycznie przed migracją).
Odłączenie konta w UI wyłącza wpływ na TDEE bez wydania.

## Weryfikacja
- `cd /config/addons/ha-dieta-app/dieta/app && uv run pytest -q` (nowe: `test_garmin.py`, `test_garmin_sync.py`, `test_targets.py`,
  `test_web_garmin.py`, bilans z `activity_day`).
- Lokalnie (dane `~/budget_dev`-wzorzec, dev serwer): podłączenie klucza z `secret-run`, `activity_day` ma 30 wierszy.
- Na żywo: `docker exec … python3 -I -` → liczba wierszy `activity_day` osoby 1, wartość dzisiejsza rośnie między synchronizacjami;
  Playwright-HA przez ingress: karta profilu pokazuje „TDEE: Garmin”, `/dzis` „Spalone wg Garmina”, `/bilans` kolumna spalone.

## Stan
- 2026-12-02: plan zatwierdzony. E13a: sonda `~/dev/garmin-spike/probe.py` gotowa, czeka na klucz od osoby 1.
- 2026-12-02: **E13a ZROBIONE — GO** (sonda na żywym koncie osoby 1). Nadpisuje wcześniejsze założenia o API:
  - zły klucz → HTTP 401; wymiana klucza → 200, token JWT ważny 24 h (claim `exp`).
  - `dailysummaries` zwraca obiekt `{"data": [ ... ]}`; zakresy 14/30/180/365 dni → 200, wszystkie dni z kcal.
  - Pola dnia: `calendarDate`, `calories.burnedResting|burnedActive|burnedTotal`, `movement.steps.value`,
    `intensityMinutes.moderate|vigorous`, `includesWellnessData`, `wellnessChronology.endTimestampLocal`.
  - Dzień bieżący cząstkowy (spoczynkowe też rosną; pełne spoczynkowe ≈ stałe). `endTimestampLocal` = „dane do HH:MM”.
  - W 365 dniach brak dni bez `includesWellnessData`; mimo to do średniej brać tylko dni z `true`.
  - Pole daty wygaśnięcia klucza: w claimach tokenu nie szukane dalej; wystarcza reakcja na 401.
- Do E13c: w `activity_day` dodać `data_until` (TEXT) i `wellness` (INTEGER).
- Dane z sondy to prawdziwe dane zdrowotne: fixture testowy w repo tylko z wartościami syntetycznymi.
- Następny: E13b (najpierw `docs/PLAN_E13b.md` z sekcją Wykonawca; E13b–E13e można pogrupować wg skilla `roadmap`).
- 2026-12-02: **E13b ZROBIONE** (`44574df`, plan `docs/PLAN_E13b.md`): `dieta/garmin.py` + 67 testów; verifier APPROVE;
  1180 testów, ruff i mypy czyste (pytest z `--basetemp` w `/dev/shm`, na dysku kontenera bieg przekracza 580 s).
  Niewypchnięte. Drobne do wydania: brak asercji o braku tokenu/URL w błędach `daily_summaries`.
- Następny: **E13c** (migracja v15; w `activity_day` także `data_until`, `wellness`).
- 2026-12-02: **E13c ZROBIONE** (`538e828`, plan `docs/PLAN_E13c.md`): migracja v15 (`garmin_account`, `activity_day`
  z `data_until`, `wellness`), `GarminAccount`/`ActivityDay` + metody `Store`; verifier APPROVE; 1189 testów, ruff
  i mypy czyste. Niewypchnięte. Dla E13d: settery konta dla nieistniejącego wiersza to ciche no-opy.
  Ustalenia: disconnect = `delete_garmin_account` (dni zostają); E13f bierze TDEE z Garmina tylko, gdy konto istnieje.
- 2026-12-02: **E13d ZROBIONE** (`2911ce4`, plan `docs/PLAN_E13d.md`): `garmin_service.py`, `garmin_sync.py`, start pętli
  w `web/app.py`; verifier APPROVE; 1211 testów, ruff i mypy czyste. Niewypchnięte. Zakres sync domyka lukę po przerwie
  (od `last_sync − 1 d`, maks. 30 dni). Drobne do wydania: `test_secrets_never_leak` z prawdziwym JWT i asercją na
  `last_error`; import fakerów między modułami testów.
- Następny: **E13e** (`docs/PLAN_E13e.md`: `web/garmin.py` + `_garmin.html`; `GarminService.view/connect/sync/disconnect`,
  kody `ok|bad_key|rate_limited|error|reconnect|not_connected|disconnected`; router potrzebuje `garmin_service` z `create_app`).
- 2026-12-02: **E13e ZROBIONE** (`bbd383c`, plan `docs/PLAN_E13e.md`): `web/garmin.py`, `_garmin.html`, `zepp_time` → `fmt_ts`;
  verifier APPROVE; 1226 testów, ruff i mypy czyste. Niewypchnięte. Drobne do wydania: `test_secrets_never_leak`
  w `test_web_garmin.py` obejmuje tylko `ok`/`bad_key` (dodać `reconnect` i błąd sync); UI obejrzeć w przeglądarce.
- Następny: **E13f** (`docs/PLAN_E13f.md`: TDEE z Garmina w `targets.py`; `sonnet-worker` + `verifier`; w profilu
  checkbox „Używaj TDEE z Garmina”, domyślnie wł.; tylko gdy konto istnieje i dni z `wellness`).
- 2026-12-02: **E13f ZROBIONE** (`b427e1f`, plan `docs/PLAN_E13f.md`): TDEE = średnia z Garmina (≥10 pełnych dni
  z 14), przełącznik w sekcji „Konto Garmin” (`meta` `garmin_tdee_off:{pid}`, bez migracji, przeżywa rozłączenie);
  verifier APPROVE; 1245 testów, ruff i mypy czyste. Niewypchnięte. Cel liczony z dzisiejszego stanu także dla
  minionych tygodni w bilansie (jak dotąd przy zmianie wagi). Formularza nie oglądano w przeglądarce.
- Następny: **E13g** (`docs/PLAN_E13g.md`: spalone/kroki/minuty w `realization.py`, `/dzis`, `/bilans`;
  `sonnet-worker` + `verifier`). Potem wydanie 0.9.0.
- 2026-12-02: **E13g ZROBIONE** (`905338e`, plan `docs/PLAN_E13g.md`) + `simplify` (`f1b2eb3`: `web/account.py`,
  `ActivityDay.burned_kcal`, `activity_day_count`, `tests/garmin_fakes.py`; zaległe testy wycieku sekretów dopisane);
  verifier APPROVE; 1272 testy, ruff i mypy czyste. Niewypchnięte. Render 390 px obejrzany na zrzutach (/dzis, /bilans).
- 2026-12-02: **`code-review high` zrobiony — 6 ustaleń, NIEPOPRAWIONE** (następny etap `13-fix-release`):
  1. WAŻNE `garmin_service.py:176`: `complete` zależy tylko od `date < today`; niepełny dzień (zegarek zsynchronizowany
     ostatnio np. o 14:00) wchodzi do TDEE i bilansu jako pełny. Poprawka: `complete` tylko, gdy `data_until` sięga
     końca dnia (oba formaty; najpierw sprawdzić na fixture/spike, jaka godzina oznacza pełny dzień).
  2. WAŻNE `_start_day`: po udanym syncu cofa się tylko do `today-2`; dni dosłane później nie wracają.
     Poprawka: zawsze pobierać 30 dni (jedno zapytanie).
  3. `realization.py` bilans: dzień bez wpisów daje fałszywy deficyt. Poprawka: różnica (dzień i tydzień,
     także /dzis w przeszłości) tylko gdy zjedzone > 0; suma „z N dni” po tych samych dniach.
  4. `web/app.py:137`: przy TDEE z Garmina propozycja kcal wraca codziennie — ukrywać przy różnicy < 50 kcal.
  5. `activity_day_count` liczy też dni bez danych — liczyć `wellness=1 AND total_kcal>0`.
  6. `garmin.py:108`: `IncompleteRead` przy czytaniu ciała błędu → 500; łapać `http.client.HTTPException`.
- 2026-12-02: **E13h ZROBIONE** (`189e60f`, plan `docs/PLAN_E13h.md`): wszystkie 6 ustaleń poprawione; verifier APPROVE.
  Sonda na żywym API: zamknięty dzień ma `endTimestampLocal` = następny dzień 00:00.
- 2026-12-02: **0.9.0 WYDANE** (`1d33cf1`, tag `v0.9.0`), zainstalowane na HA. 1299 testów, ruff i mypy czyste;
  pubguard 0 flag. Na żywo (390 px, ingress): wersja 0.9.0, „Konto Garmin” na obu kartach profilu, bez przewijania
  w poziomie, „Dziś” i „Bilans” bez konta bez zmian, konsola bez błędów.
- **Otwarte (czeka na osobę 1):** wklejenie klucza w profilu → weryfikacja z sekcji „Weryfikacja” (liczba dni,
  „TDEE: Garmin”, „Spalone wg Garmina” na „Dziś”, kolumna w „Bilansie”, dzisiejsza wartość rośnie po synchronizacji).
- 2026-12-02: **E13 ZAMKNIĘTA.** Konto osoby 1 podłączone przez formularz ingress (na prośbę użytkownika, skryptem
  `~/dev/garmin-spike/connect.py` przez `secret-run garmin,ha`). Na żywo: 31 dni, „TDEE: Garmin, średnia 14 dni (14 dni)”,
  „Spalone wg Garmina … (do HH:MM)” na „Dziś”, kolumna spalone w „Bilansie” (bez wpisów: bez różnicy), „Synchronizuj
  teraz” działa, konsola bez błędów. Nie zaobserwowano wzrostu dzisiejszej wartości (zegarek nie dosłał nowych danych)
  ani godzinnego przebiegu pętli w tle.
