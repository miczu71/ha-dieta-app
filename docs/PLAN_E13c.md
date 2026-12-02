# PLAN E13c — migracja v15: konto Garmin i dni aktywności

Etap fundamentu z `docs/ROADMAP_E13.md`: schemat, dataclassy, metody `Store` i testy. Bez serwisu, sync i UI.
Paczka „ryzyko” (migracja żywej bazy) → `sonnet-worker` + `verifier`.

## Wykonawca

**Katalog roboczy `dieta/app`. Pliki:** `src/dieta/store.py`, nowy `tests/test_garmin_store.py`, oraz w istniejących
testach wyłącznie asercje numeru wersji schematu.

**Zmiany w `store.py`:**
1. Na końcu `_MIGRATIONS` nowy wpis z komentarzem `# v15 (E13c): ...` (istniejących wpisów nie ruszać) — same nowe tabele:
```sql
CREATE TABLE garmin_account (
    person_id INTEGER PRIMARY KEY CHECK(person_id IN (1,2)),
    api_key TEXT NOT NULL, token TEXT, token_exp_ts INTEGER,
    status TEXT NOT NULL CHECK(status IN ('linked','reconnect')),
    last_sync_ts INTEGER, last_error TEXT
);
CREATE TABLE activity_day (
    person_id INTEGER NOT NULL CHECK(person_id IN (1,2)), day TEXT NOT NULL,
    total_kcal INTEGER, active_kcal INTEGER, bmr_kcal INTEGER, steps INTEGER, active_minutes INTEGER,
    wellness INTEGER NOT NULL, data_until TEXT, complete INTEGER NOT NULL, synced_ts INTEGER NOT NULL,
    PRIMARY KEY (person_id, day)
);
```
2. `BACKUP_BEFORE_VERSIONS` += `15`; uzupełnij komentarz nad krotką.
3. Dataclassy (frozen) obok `ZeppAccount`:
   - `GarminAccount(person_id: int, api_key: str (repr=False), token: str | None (repr=False), token_exp_ts: int | None,
     status: Literal["linked","reconnect"], last_sync_ts: int | None, last_error: str | None)`.
   - `ActivityDay(day: date, total_kcal, active_kcal, bmr_kcal, steps, active_minutes: int | None, wellness: bool,
     data_until: str | None, complete: bool, synced_ts: int)`.
4. Metody `Store` (sekcja „Garmin: konto i dni aktywności (migracja v15)”, styl jak metody Zepp; każda zaczyna od
   `_check_person`):
   - `garmin_account(person_id) -> GarminAccount | None`
   - `save_garmin_account(account)` — upsert po `person_id`.
   - `set_garmin_token(person_id, token: str | None, exp_ts: int | None)`
   - `set_garmin_status(person_id, status, *, last_error=None)`
   - `set_garmin_last_sync(person_id, ts)` — ustawia `last_sync_ts` i czyści `last_error`.
   - `delete_garmin_account(person_id)` — kasuje wiersz konta (klucz i token znikają); `activity_day` zostaje (historia).
   - `upsert_activity_days(person_id, rows: Sequence[ActivityDay])` — jedna transakcja; konflikt `(person_id, day)`
     nadpisuje wszystkie kolumny; pusta lista = bez zapisu (nie podbija `data_version`).
   - `activity_days(person_id, start: date, end: date) -> list[ActivityDay]` — zakres domknięty, rosnąco po dniu;
     `day` jako `date`, `wellness`/`complete` jako `bool`.

**Testy `tests/test_garmin_store.py`** (wzorzec: `test_migration_v13_to_v14_...` w `tests/test_store.py`):
migracja v14→v15 (dane zostają, obie tabele, kopia `.pre-v15` z `user_version` 14); round-trip konta i brak klucza
oraz tokenu w `repr` (wartości-sentinele); settery; usunięcie konta zostawia dni i nie rusza drugiej osoby; upsert
nadpisuje (dzień cząstkowy → pełny), `None` i `0` zachowane; zakres domknięty i separacja osób; pusta lista nie
zmienia `data_version`; zła osoba → `ValueError`. Dane wyłącznie syntetyczne.

**Istniejące testy:** podnieś `14` → `15` tam, gdzie oznacza bieżącą wersję schematu / `len(_MIGRATIONS)`
(`grep -rn "== 14" tests`; sprawdź każde trafienie — `body_age_days == 14` w `test_targets.py` zostaje; wersje
w kopiach `.pre-vN` i wycinki `_MIGRATIONS[:N]` zostają).

**Test:** `cd dieta/app && uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/<nowa-nazwa> -o tmp_path_retention_policy=failed`;
`uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.

**DONE:** migracja, dataclassy i metody są; nowe testy pokrywają listę; cały pytest, ruff i mypy zielone.

**NIE RÓB:** innych plików `src/`, `config.yaml`, CHANGELOG, `pyproject.toml`; commitów; `rm -rf`; imion osób w repo.

## Dla kolejnych etapów
- E13d: disconnect = `delete_garmin_account`; ponowne podłączenie dociąga 30 dni.
- E13f: TDEE z Garmina tylko, gdy konto istnieje (historia po odłączeniu nie wpływa na cel).
