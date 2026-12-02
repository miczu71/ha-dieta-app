# PLAN E13d — serwis Garmin i synchronizacja w tle

Etap z `docs/ROADMAP_E13.md`: `garmin_service.py`, `garmin_sync.py`, start z `web/app.py`. Bez tras i szablonów (E13e).
Wykonawca: `haiku-worker` + `verifier`.

## Wykonawca

**Katalog roboczy `dieta/app`. Pliki:** nowe `src/dieta/garmin_service.py`, `src/dieta/garmin_sync.py`,
`tests/test_garmin_service.py`, `tests/test_garmin_sync.py`; zmiana w `src/dieta/web/app.py`.
Wzorce: `zepp_service.py`, `zepp_sync.py`, `tests/test_zepp_sync.py`. API klienta: `garmin.py`; metody bazy:
sekcja „Garmin” w `store.py`.

**`garmin_service.py`:**
- `reconnect_pushed_key(pid) -> str` = `f"garmin_reconnect_pushed:{pid}"`.
- `Outcome(code: str, n: int | None = None)` (frozen) — własny dataclass.
- `GarminView(status: str | None, last_sync_ts: int | None, last_error: str | None, count: int)` (frozen; bez klucza
  i tokenu). `count` = liczba wierszy `activity_days(pid, date.min, date.max)`; liczona także bez konta.
- `GarminService(store, *, http: Http = garmin.default_http, now: Callable[[], float] = time.time)`; metody
  synchroniczne (wołane przez `asyncio.to_thread`).
- `view(pid) -> GarminView`.
- `connect(pid, api_key) -> Outcome`: najpierw `garmin.exchange_token(api_key.strip(), http=...)`.
  `GarminAuthError` → `"bad_key"`, `GarminRateLimited` → `"rate_limited"`, inny `GarminError` → `"error"`;
  w tych trzech przypadkach baza bez zmian (działające stare konto zostaje). Sukces: `save_garmin_account` ze
  statusem `linked`, nowym tokenem i exp, `last_sync_ts=None`, `last_error=None`; `set_meta(reconnect_pushed_key, "")`;
  zwraca `self.sync(pid)`.
- `sync(pid) -> Outcome`:
  - brak konta → `"not_connected"`; status `reconnect` → `"reconnect"` (bez sieci).
  - `today = date.fromtimestamp(now())`. `last_sync_ts is None` → `start = today - 30 dni`; inaczej
    `start = max(today - 30, min(today - 2, date.fromtimestamp(last_sync_ts) - 1 dzień))` (po przerwie domyka lukę).
  - Token z bazy, gdy jest, `token_exp_ts` nie jest `None` i `now() < token_exp_ts - 60`; inaczej wymiana klucza
    i `set_garmin_token`. Gdy `daily_summaries` z tokenem **z bazy** rzuci `GarminAuthError` → jedna nowa wymiana
    i jedna ponowna próba.
  - `GarminAuthError` (końcowy) → `set_garmin_status(pid, "reconnect", last_error=str(exc))`, `"reconnect"`.
    `GarminRateLimited` → status `linked` + `last_error`, `"rate_limited"`. Inny `GarminError` → tak samo, `"error"`.
  - Sukces: `upsert_activity_days` (`GarminDay` → `ActivityDay`: `day=date.fromisoformat(d.date)`,
    `complete = day < today`, `synced_ts=int(now())`, reszta pól 1:1), `set_garmin_last_sync(pid, int(now()))`,
    `set_garmin_status(pid, "linked", last_error=None)`, `Outcome("ok", len(rows))`.
  - W czasie sieci user może odłączyć albo podmienić klucz: przed każdym zapisem konta (token, status, last_sync)
    i przed upsertem dni sprawdź, że `store.garmin_account(pid)` istnieje i ma ten sam `api_key`; inaczej
    `Outcome("not_connected")` bez zapisu.
- `disconnect(pid) -> Outcome`: `delete_garmin_account` (dni zostają), `"disconnected"`.
- Logi: tylko komunikaty `GarminError` (bezpieczne) i `person_id`; nigdy klucz ani token.

**`garmin_sync.py`:** `FIRST_DELAY_S = 5 * 60`, `INTERVAL_S = 3600`; `run_once(service, store, settings,
sender=push.send) -> dict[int, str]`, `_loop`, `start(service, store, settings) -> asyncio.Task[None]` — jak
`zepp_sync.py`, bez opcji w ustawieniach (pętla zawsze, działa tylko na istniejących kontach). Konto `linked` →
`sync`; wyjątek z jednej osoby (`log.exception` NIE — loguj tylko `type(exc).__name__`) nie zatrzymuje drugiej.
Konto `reconnect` + `settings.push_notify` + pusta flaga → push `"Odnów klucz Garmin — {person_name(...)}"`,
tytuł `"Dieta"`, ścieżka `push._panel_path()`; flaga ustawiana tylko, gdy sender zwróci `True`.

**`web/app.py`:** `create_app` dostaje `garmin_http: garmin.Http | None = None`,
`garmin_now: Callable[[], float] | None = None`; tworzy `GarminService`; w `lifespan` obok `zepp_task` dopisz
`tasks.append(start_garmin_sync(garmin_service, store, settings))`.

**Testy** (bez sieci i sleep; fałszywe `http` zwracające `garmin.HttpResult`, token = syntetyczny JWT z `exp`;
dane wyłącznie syntetyczne, imiona testowe jak w `test_zepp_sync.py`):
- serwis: connect ok → konto `linked`, 31 dni w zapytaniu, `complete` False tylko dziś; zły klucz nie zapisuje nic
  i nie psuje starego konta; 429 i 500; ważny token z bazy → zero wymian; wygasły → jedna wymiana; 401 na tokenie
  z bazy → wymiana i sukces; 401 po świeżej wymianie → `reconnect`; zakres przy `last_sync` świeżym (3 dni),
  sprzed 10 dni (domyka lukę) i sprzed 90 dni (obcięte do 30); disconnect zostawia dni; odłączenie w trakcie
  `http` → brak konta i brak zapisu dni; klucz i token nie występują w `repr(view)`, `last_error` ani `caplog`.
- sync: tylko konta `linked`; push raz na utratę klucza, ponownie po `connect` i kolejnej utracie; sender `False`
  → próba w następnym przebiegu; brak `push_notify` → bez pusha; wyjątek jednej osoby nie blokuje drugiej;
  `start` zwraca zadanie, które można anulować.

**Test:** `cd dieta/app && uv run --extra dev pytest -q -p no:cacheprovider --basetemp=/dev/shm/<nowa-nazwa> -o tmp_path_retention_policy=failed`;
`uv run ruff check . && uv run ruff format --check . && uv run --extra dev mypy`.

**DONE:** oba moduły, start w `app.py`, testy z listy; cały pytest, ruff i mypy zielone.

**NIE RÓB:** zmian w `garmin.py`, `store.py`, `zepp*.py`, szablonach, `config.yaml`, CHANGELOG, `pyproject.toml`;
commitów; `rm -rf`; imion prawdziwych osób w repo.
