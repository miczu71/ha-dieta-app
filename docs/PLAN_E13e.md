# PLAN E13e — UI „Konto Garmin”

Etap z `docs/ROADMAP_E13.md`: trasy i sekcja na karcie profilu. Logika gotowa w `garmin_service.py` (E13d).
Wykonawca: `haiku-worker` + `verifier`.

## Wykonawca

**Katalog roboczy `dieta/app`. Pliki:** nowe `src/dieta/web/garmin.py`, `src/dieta/web/templates/_garmin.html`,
`tests/test_web_garmin.py`; zmiany w `src/dieta/web/app.py` i `src/dieta/web/templates/profiles.html`.
Wzorce: `web/zepp.py`, `templates/_zepp.html`, `tests/test_web_zepp.py`; fałszywe `http`, `jwt()`, `summaries()`,
`Clock`, `FakeGarmin` są w `tests/test_garmin_service.py` (importuj jak `test_web_zepp.py` importuje z `test_zepp_service`).

**`web/garmin.py`:** `make_garmin_router(service: GarminService) -> APIRouter`, `banner(code, n, pid)` jak w `web/zepp.py`.
- Trasy POST: `/garmin/{person_id}/connect` (`api_key: str = Form("")`), `/garmin/{person_id}/sync`,
  `/garmin/{person_id}/disconnect`. Osoba spoza `PERSON_IDS` → 404. Serwis przez `asyncio.to_thread`.
- Redirect 303: `../../?garmin=<kod>[&n=<liczba>]&p=<osoba>`. Klucz nigdy w adresie, odpowiedzi, logu.
- `connect` z pustym kluczem (po `strip()`) → `Outcome("bad_key")` bez wołania serwisu.
- `BANNERS`: `ok` status „Połączono z Garminem.” (z `n`: „Zsynchronizowano dni: {n}.”); `bad_key` alert „Klucz odrzucony.
  Sprawdź, czy wkleiłeś cały klucz i czy nie wygasł.”; `rate_limited` alert „Garmin ogranicza liczbę zapytań. Spróbuj później.”;
  `error` alert „Nie udało się pobrać danych z Garmina. Spróbuj później.”; `reconnect` alert „Klucz do odnowienia — wklej nowy.”;
  `not_connected` alert „Konto Garmin nie jest połączone.”; `disconnected` status „Konto Garmin rozłączone (historia dni zostaje).”.
  Nieznany kod → `None`.

**`_garmin.html`:** `<details class="dz-details">` z `<summary>Konto Garmin</summary>`, styl i klasy jak `_zepp.html`
(ikony inline SVG tym samym makrem — skopiuj potrzebne ścieżki; żadnych emoji). `open`, gdy jest baner tej osoby albo
status `reconnect`. Dane: `c.person_id`, `garmin_views[c.person_id]` (`status`, `last_sync_ts`, `last_error`, `count`).
- Formularz klucza (makro): `<input type="password" name="api_key" autocomplete="off" required>` (bez `value`),
  `action="garmin/{{ pid }}/connect"`, przycisk „Połącz”; pod nim instrukcja: „Klucz utworzysz na connect.garmin.com →
  Ustawienia → Personal API Token (ważny od 30 dni do roku). Dane pobierane co godzinę.”
- Brak konta (`status` None): opis „Połącz konto, aby bilans uwzględniał kalorie spalone wg zegarka.”, formularz;
  gdy `count > 0` dodatkowo „Zapisanych dni: N”.
- `linked`: „Połączono. Dni z danymi: N · ostatnia synchronizacja: …” (`zepp_time` przemianuj w `app.py` i `_zepp.html`
  na `fmt_ts`), `last_error` jako alert, przyciski „Synchronizuj teraz” i „Rozłącz”.
- `reconnect`: alert „Klucz do odnowienia — Garmin odrzucił obecny klucz.” (+ `last_error` w nawiasie), „Dni z danymi: N”,
  formularz nowego klucza i przycisk „Rozłącz”.

**`app.py`:** `include_router(make_garmin_router(garmin_service))` zawsze (bez flagi); w `index` parametr `garmin: str = ""`
— uwaga na kolizję z modułem `garmin` importowanym w tym pliku: użyj `garmin_code: str = Query("", alias="garmin")`;
w `load()` dodaj `garmin_views = {pid: garmin_service.view(pid) ...}`; do kontekstu `garmin_views`, `garmin_banner`.
`n` i `p` są wspólne z Zeppem (w jednym redirectcie jest tylko `zepp` albo `garmin`).

**`profiles.html`:** `{% include "_garmin.html" %}` zaraz po linii z `_zepp.html`.

**Testy** (`tests/test_web_garmin.py`, bez sieci; imiona testowe jak w `test_web_zepp.py`; dane syntetyczne):
connect ok → `../../?garmin=ok&n=<N>&p=1`, strona po redirectcie pokazuje baner i „Połączono”; zły klucz → `bad_key`,
alert, brak konta; pusty klucz → `bad_key` bez wywołania `http`; sync i disconnect; sync bez konta → `not_connected`;
stan `reconnect` renderuje „Klucz do odnowienia” i pole password; osoba 3 → 404 dla 3 tras; nieznany kod w `?garmin=`
nie trafia do HTML; klucz i token nie występują w `Location`, w HTML strony ani w `caplog` (każdy stan);
rozłączona druga osoba nie widzi banera pierwszej; sekcja widoczna także przy `zepp_enabled=False`.

**Test:** `cd dieta/app && uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/<nowa-nazwa> -o tmp_path_retention_policy=failed`;
`uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.

**DONE:** pliki i testy z listy, cały pytest, ruff i mypy zielone.

**NIE RÓB:** zmian w `garmin.py`, `garmin_service.py`, `garmin_sync.py`, `store.py`, `zepp*.py`, `web/zepp.py`,
`config.yaml`, CHANGELOG, `pyproject.toml`; commitów; `rm -rf`; imion prawdziwych osób w repo.
