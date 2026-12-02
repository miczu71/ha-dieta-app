# PLAN E13b — klient Garmin Personal API (`dieta/garmin.py`)

Etap fundamentu z `docs/ROADMAP_E13.md`: sam moduł + testy, bez migracji, UI i podpięcia do reszty kodu.
Wynik sondy (sekcja „Stan” roadmapy) nadpisuje wcześniejsze założenia o API.

## Wykonawca

**Pliki (tylko te dwa, oba nowe), katalog roboczy `dieta/app`:**
1. `src/dieta/garmin.py`
2. `tests/test_garmin.py`

**Wzorzec:** `src/dieta/zepp.py` + `tests/test_zepp.py` (styl, szew `http=`, `default_http`, `read_limited`
z `dieta.http_limit`, komunikaty po polsku). Tylko stdlib.

**API modułu:**
```python
BASE = "https://personal.connectapi.garmin.com"
URL_TOKEN = BASE + "/personalapitoken-service/personal-api/personal-api-key/token"
URL_SUMMARIES = BASE + "/usersummary-service/v2/dailysummaries"

class GarminError(Exception)            # komunikat bezpieczny do logu/meta
class GarminAuthError(GarminError)      # 401/403: klucz zły lub wygasły
class GarminRateLimited(GarminError)    # 429

@dataclass(frozen=True) class HttpResult: status: int; body: str = field(repr=False)
Http = Callable[..., HttpResult]        # http(method, url, *, params=None, headers=None)

@dataclass(frozen=True) class GarminToken: token: str = field(repr=False); exp_ts: int | None

@dataclass(frozen=True) class GarminDay:
    date: str                 # calendarDate, "RRRR-MM-DD"
    total_kcal: int | None    # calories.burnedTotal
    active_kcal: int | None   # calories.burnedActive
    bmr_kcal: int | None      # calories.burnedResting
    steps: int | None         # movement.steps.value
    active_minutes: int | None  # intensityMinutes.moderate + vigorous
    wellness: bool            # includesWellnessData is True
    data_until: str | None    # wellnessChronology.endTimestampLocal, napis bez zmian

def default_http(method, url, *, params=None, headers=None) -> HttpResult
def exchange_token(api_key: str, *, http: Http = default_http) -> GarminToken
def daily_summaries(token: str, start: date, end: date, *, http: Http = default_http) -> list[GarminDay]
```

**Zachowanie:**
- `default_http`: jedyne miejsce dotykające sieci; timeout 20 s; limit 5 MB (`read_limited`); **bez przekierowań**
  (nagłówek `Authorization` nie może polecieć gdzie indziej); 3xx/4xx/5xx zwraca jako `HttpResult`; błędy sieci
  i za duża odpowiedź → `GarminError` (`from None`).
- `exchange_token`: `POST URL_TOKEN`, nagłówki `Authorization: ApiKey <klucz>`, `Accept: */*`. Odpowiedź 200 to
  **goły tekst** (JWT), po `strip()`. Pusty albo z białymi znakami w środku → `GarminError`. `exp_ts` z claimu `exp`
  (base64url z dopełnieniem); gdy token nie jest JWT albo `exp` nie jest liczbą → `None`.
- `api_key`: po `strip()`; pusty, z białymi/sterującymi znakami albo spoza ASCII → `GarminAuthError`, bez wywołania `http`.
- `daily_summaries`: `GET URL_SUMMARIES`, `params={"startDate": iso, "endDate": iso}`, `Authorization: Bearer <token>`.
  `end < start` → `ValueError`. Odpowiedź: obiekt `{"data": [ {...} ]}`; inny kształt (nie JSON, nie obiekt, `data`
  nie jest listą) → `GarminError`. Pusta lista jest poprawna.
- Statusy (oba wywołania): 401/403 → `GarminAuthError`, 429 → `GarminRateLimited`, inne ≠ 200 → `GarminError`
  z numerem statusu.
- Wiersz bez poprawnej daty ISO w `calendarDate` albo niebędący obiektem jest pomijany. Gdy lista jest niepusta,
  a wszystkie wiersze pominięte → `GarminError` (zmiana kształtu API nie może wyglądać jak „brak danych”).
- Liczby: brak, `null`, `bool`, nie-liczba, ujemna, nieskończona → `None`; float zaokrąglany. Zero zostaje zerem.
  Brak całej sekcji (`calories`, `movement`, `intensityMinutes`, `wellnessChronology`) → `None`.
  `active_minutes` = suma obecnych z dwóch pól; `None`, gdy brak obu.
- Wynik posortowany rosnąco po dacie.
- Żaden wyjątek ani `repr` nie zawiera klucza, tokenu ani URL-a.

**Seamy testów:** wyłącznie parametr `http` (fałszywa funkcja) i, dla `default_http`, podmiana openera modułu.
Zero sieci. Fixture w teście **wyłącznie syntetyczny** (okrągłe, zmyślone wartości, zmyślone daty) — nie czytaj
ani nie kopiuj niczego z `~/dev/garmin-spike/`.

**Test:** `cd dieta/app && uv run pytest -q tests/test_garmin.py`, potem całość `uv run pytest -q`;
`uv run ruff check src tests` (jeśli ruff jest w projekcie).

**DONE:** oba pliki istnieją, testy pokrywają każdy punkt „Zachowanie”, cały pytest i ruff zielone.

**NIE RÓB:** nie ruszaj innych plików (w tym `pyproject.toml`, `store.py`, `config.yaml`, CHANGELOG), nie commituj,
nie łącz się z siecią, nie wpisuj imion osób do repo.
