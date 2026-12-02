# PLAN E13h — poprawki po `code-review high` E13

Etap `13-fix-release` z `docs/ROADMAP_E13.md`. Wykonawca: `sonnet-worker` + `verifier`.

Sonda na żywym API (2026-12-02, 365 dni): zamknięty dzień ma `endTimestampLocal` = **następny dzień 00:00**
(`2030-01-02T00:00:00.0` dla dnia 2030-01-01; 363 dni po 24 h, dzień zmiany czasu 25 h), dzień trwający — godzinę
ostatnich danych (`…T18:09:00.0`).

## Wykonawca

**Katalog roboczy `dieta/app`.** Pliki: `src/dieta/{garmin.py,garmin_service.py,realization.py,store.py,web/app.py}`,
`src/dieta/web/templates/{dzis.html,bilans.html}`, testy w `tests/`.

1. **`complete`** (`garmin_service.py`): dzień pełny tylko, gdy `date < today` **i** `data_until` sięga końca dnia:
   data w `data_until` > data dnia, albo ta sama data i godzina >= 23:59. Format: `RRRR-MM-DD[T ]GG:MM…`
   (sekundy, ułamek, strefa opcjonalne). `None` albo nierozpoznany napis → niepełny. Domyślne dane fakerów
   (`tests/garmin_fakes.py`) dostosuj tak, by zamknięte dni miały realistyczny koniec.
2. **Zakres sync**: zawsze `today - 30 d .. today` (jedno zapytanie); `_start_day` i zależność od `last_sync_ts` usuń.
3. **Różnica zjedzone − spalone tylko, gdy zjedzone > 0** (dzień bez wpisów to nie deficyt):
   - `/dzis` (każdy dzień): spalone, kroki, minuty jak dziś; bez fragmentu „zjedzone − spalone”, gdy zjedzone == 0.
   - `/bilans` dzień: spalone pokazane, wiersz „różnica” tylko przy zjedzone > 0.
   - `/bilans` tydzień: `burned_kcal`, `burned_eaten_kcal`, `burned_days` liczone tylko po dniach zamkniętych,
     ze spalonymi i zjedzone > 0 (brak takich → „—”).
4. **Propozycja kcal** (`web/app.py` `build_card`): gdy `target.tdee_source == "garmin"`, nie pokazuj propozycji,
   która różni się od `target.kcal` o mniej niż 50 kcal. Przy `pal` bez zmian.
5. **`Store.activity_day_count`**: liczy tylko `wellness = 1 AND total_kcal > 0`.
6. **`garmin.default_http`**: `http.client.HTTPException` (np. `IncompleteRead`) przy czytaniu ciała błędu traktuj
   jak `OSError` (puste ciało, kod HTTP zostaje).

Każdy punkt ma test, który pada bez poprawki (dane syntetyczne).

**Test:** `uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/<nowa-nazwa> -o tmp_path_retention_policy=failed`;
`uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.

**DONE:** 6 punktów z testami, cały pytest, ruff i mypy zielone.

**NIE RÓB:** migracji, zmian w `targets.py`, `config.yaml`, CHANGELOG, `pyproject.toml`; commitów; `rm -rf`;
imion prawdziwych osób w repo.
