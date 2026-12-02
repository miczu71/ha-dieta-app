# PLAN E13g — bilans dnia ze spalonymi kcal z Garmina

Etap z `docs/ROADMAP_E13.md`. Wykonawca: `sonnet-worker` + `verifier`.

## Wykonawca

**Katalog roboczy `dieta/app`. Pliki:** `src/dieta/realization.py`, `src/dieta/web/dzis.py` (tylko jeśli potrzebne),
`src/dieta/web/templates/dzis.html`, `src/dieta/web/templates/bilans.html`, `src/dieta/web/static/` (tylko CSS, gdy
niezbędne), testy `tests/test_realization.py`, `tests/test_web_dzis.py`.

**Źródło danych:** `store.activity_days(pid, start, end)`, tylko gdy `store.garmin_account(pid)` istnieje (status dowolny;
przełącznik TDEE nie ma tu znaczenia). Dzień ma dane, gdy `wellness` i `total_kcal > 0`; inaczej jak brak wiersza.

**`realization.py`:**
- `PersonDayLog` (nowe pola na końcu, z domyślnymi): `garmin: bool = False` (konto istnieje), `burned_kcal: int | None`,
  `burned_partial: bool` (= nie `complete`), `burned_until: str | None` (HH:MM z `data_until`, tylko dla cząstkowego;
  nierozpoznany napis → None), `steps: int | None`, `active_minutes: int | None`.
- `PersonDayTotals`: `burned_kcal: int | None = None` — tylko dzień **zamknięty** (`date < today` i `complete`) z danymi.
- `PersonWeek`: `garmin: bool = False`, `burned_kcal: int | None` (suma `burned_kcal` dni; None, gdy żaden),
  `burned_eaten_kcal: float` (zjedzone **tylko z tych samych dni**, żeby różnica tygodnia porównywała to samo),
  `burned_days: int`.
- Format `data_until`: `2030-01-02T23:59:00`, bywa też ze spacją i strefą (`2030-01-01 23:00 +01`).

**`dzis.html`** (karta „Bilans dnia”, pod osobą z `garmin`):
- z danymi: `Spalone wg Garmina: X kcal` + ` (do HH:MM)` gdy cząstkowy i godzina znana; `zjedzone − spalone: ±Y kcal`
  (ze znakiem); kroki i minuty aktywności, każde tylko gdy nie None (0 to wartość, pokazać);
- bez danych: `Spalone wg Garmina: —`, bez różnicy.
- Bez konta Garmin HTML karty bez zmian.

**`bilans.html`:** dla każdej osoby z `garmin` dodatkowa kolumna `<th>{label}: spalone</th>` zaraz po jej kolumnie.
Komórka dnia: spalone i pod spodem `różnica ±Y` (zjedzone − spalone); brak danych, dzień niezamknięty, dziś
i przyszłość → `—` (nigdy 0). Wiersz „Tydzień”: suma i różnica z `burned_eaten_kcal`, z dopiskiem `z N dni`; brak → `—`.
„Bez odpowiedzi” i „Zostało porcji” w tej kolumnie puste. Caption uzupełnić o spalone tylko, gdy kolumna jest.
Bez konta tabela bez zmian. Tabela ma się mieścić na telefonie (390 px) przy jednej dodatkowej kolumnie.

**Testy** (dane syntetyczne): bez konta (mimo wierszy `activity_day`) pola puste i brak tekstu „Spalone”/„spalone”
w HTML; konto bez wiersza → „—”; dzień zamknięty; dziś cząstkowy z „do HH:MM” (oba formaty `data_until`, śmieć → bez
godziny); `wellness=False`, `total_kcal` None/0 → brak danych; przeszły `complete=False` pokazany na „Dziś” jako
cząstkowy, w bilansie „—”; suma tygodnia i `burned_eaten_kcal` pomijają dni bez danych i dzisiejszy; druga osoba bez
konta bez zmian; `reconnect` nadal pokazuje dane.

**Test:** `cd dieta/app && uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/<nowa-nazwa> -o tmp_path_retention_policy=failed`;
`uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.

**DONE:** zachowanie i testy jak wyżej, cały pytest, ruff i mypy zielone.

**NIE RÓB:** migracji i zmian w `store.py`, `targets.py`, `garmin*.py`, `push.py`, `config.yaml`, CHANGELOG,
`pyproject.toml`; commitów; `rm -rf`; imion prawdziwych osób w repo.
