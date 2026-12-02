# PLAN E13f — TDEE z Garmina

Etap z `docs/ROADMAP_E13.md`. Wykonawca: `sonnet-worker` + `verifier` (logika celu, ryzyko).

## Wykonawca

**Katalog roboczy `dieta/app`. Pliki:** `src/dieta/targets.py`, `src/dieta/garmin_service.py`, `src/dieta/web/garmin.py`,
`src/dieta/web/templates/_garmin.html`, `src/dieta/web/templates/profiles.html`, `src/dieta/web/app.py` (tylko `Card`/`build_card`),
testy `tests/test_targets.py`, `tests/test_garmin_service.py`, `tests/test_web_garmin.py`.

**Przełącznik** (bez migracji): klucz `meta` `garmin_tdee_off:{person_id}`; `"1"` = wyłączony, brak/`""` = włączony.
Przeżywa rozłączenie i ponowne połączenie. Funkcja klucza obok `person_targets` w `targets.py` (`tdee_off_key`),
`GarminService` importuje ją stamtąd (`targets.py` nie importuje serwisu).

**`targets.py`:** stałe `GARMIN_WINDOW_DAYS = 14`, `GARMIN_MIN_DAYS = 10`. `PersonTarget` dostaje na końcu
`tdee_source: Literal["garmin", "pal"] = "pal"` i `tdee_days: int | None = None`. W `person_targets`: gdy
`store.garmin_account(person_id)` istnieje (status dowolny), przełącznik włączony i w dniach `today-14 .. today-1`
(`store.activity_days`) jest ≥ 10 dni z `complete`, `wellness` i `total_kcal > 0` → `tdee = round(mean(total_kcal))`,
`tdee_source="garmin"`, `tdee_days=<liczba tych dni>`; inaczej BMR×PAL jak dziś, `tdee_days=None`. `auto_kcal` i makro
liczone z wybranego TDEE tą samą drogą co dziś; `kcal_override` nadal wygrywa; BMR bez zmian; `kcal_suggestion` bez zmian.

**`garmin_service.py`:** `GarminView.use_tdee: bool`; `set_use_tdee(person_id, on: bool) -> Outcome` (zapis meta,
kod `tdee_on` / `tdee_off`).

**`web/garmin.py`:** POST `/garmin/{person_id}/tdee` (`use_tdee: str = Form("")`; zaznaczony checkbox = włączony,
brak pola = wyłączony), te same zasady co inne trasy (404 dla osoby spoza `PERSON_IDS`, `asyncio.to_thread`, redirect 303).
Banery `tdee_on` status „Cel liczony z TDEE Garmina (gdy jest dość danych).”, `tdee_off` status „Cel liczony z aktywności w profilu (BMR × PAL).”.

**`_garmin.html`:** gdy konto istnieje (`linked` i `reconnect`): formularz z checkboxem `<label class="dz-check">`
`name="use_tdee"` „Używaj TDEE z Garmina” (zaznaczony wg `use_tdee`), pod nim `dz-note` „Potrzeba co najmniej 10 pełnych
dni z ostatnich 14; inaczej liczy się aktywność z profilu.”, przycisk „Zapisz”. Bez JS. Bez konta — brak formularza.

**`app.py` / `profiles.html`:** `Card.tdee_days: int | None = None` ustawiane z celu; pod linią „BMR: …” gdy
`c.tdee_days` — `<p class="dz-sub">TDEE: Garmin, średnia 14 dni ({{ c.tdee_days }} dni)</p>`.

**Testy** (dane syntetyczne, bez sieci): `test_targets.py` — brak konta mimo 14 dni → pal; 9 dni → pal; 10 dni → garmin,
dokładna średnia i `tdee_days`; dzień dzisiejszy i `today-15` nie wchodzą, `today-14` i `today-1` wchodzą; `complete=False`,
`wellness=False`, `total_kcal=None`/`0` pomijane; przełącznik wyłączony → pal, ponownie włączony → garmin; `reconnect`
z danymi → garmin; `kcal_override` wygrywa przy `tdee_source="garmin"`; druga osoba bez wpływu; `auto_kcal` zgodne
z `nutrition.target_kcal(tdee_garmin, ...)`; `build_card` ustawia `tdee_days`. `test_garmin_service.py` — `view.use_tdee`
domyślnie True, `set_use_tdee` w obie strony, przeżywa `disconnect` + `connect`. `test_web_garmin.py` — trasa tdee on/off,
banery, 404 dla osoby 3, checkbox tylko przy koncie, karta pokazuje „TDEE: Garmin” tylko przy ≥10 dniach.

**Test:** `cd dieta/app && uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/<nowa-nazwa> -o tmp_path_retention_policy=failed`;
`uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.

**DONE:** zachowanie i testy jak wyżej, cały pytest, ruff i mypy zielone.

**NIE RÓB:** migracji i zmian w `store.py`, zmian w `garmin.py`, `garmin_sync.py`, `realization.py`, `plan_service.py`,
`config.yaml`, CHANGELOG, `pyproject.toml`; commitów; `rm -rf`; imion prawdziwych osób w repo.
