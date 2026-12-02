# PLAN E11/C2 — minimum posiłków z Cookidoo w planerze

Cel: wygenerowany tydzień ma co najmniej `cookidoo_min_per_week` posiłków (dzień × slot) z przepisów Cookidoo,
o ile są kandydaci pasujący kcal i znajomością; wymiany nie schodzą poniżej minimum, gdy jest zamiennik.

## Wykonawca
Paczka jedna → `haiku-worker`. TDD. Katalog testów: `dieta/app`.

Testy w porcjach na pierwszym planie (każda < 170 s), np.:
`export PATH=$HOME/.local/bin:$PATH; uv run --extra dev ruff check . && uv run --extra dev ruff format --check . && uv run --extra dev mypy`
`uv run --extra dev pytest -q -p no:cacheprovider tests/test_planner.py tests/test_plan_service.py tests/test_settings.py tests/test_config.py tests/test_web_plan.py`

### 1. `planner.py` (czysty algorytm)
- `Candidate`: pole `cookidoo: bool = False` (na końcu). `PlanConfig`: `cookidoo_min: int = 0` (na końcu).
- Nowa funkcja `_apply_cookidoo_min(ctx, blocks, used, rng, warnings)`, wołana w `generate` PO `_apply_discovery`.
  Licznik = suma `length` bloków z `cand.cookidoo`. Dopóki licznik < `cookidoo_min`: spośród wszystkich par
  (blok bez Cookidoo, kandydat) wybierz tę o największym `score(nowy) - score(stary)` i podmień blok
  (slot, start, length bez zmian; aktualizuj `used`). Kandydat: `cookidoo`, nie `dismissed`, slot w
  `slot_affinity`, nieużyty, `familiarity >= familiar_threshold` (bez obniżania progu), `_storage >= length`,
  `_history_ok` dla dni bloku, `_fit` niepusty i `err <= SLOT_TOLERANCE`. `_score` obu liczony z `main_counts`
  bez podmienianego bloku. Gdy `discovery > 0`, nie podmieniaj bloków z przepisem `familiarity <
  familiar_threshold` (to sesje „odkrywania”). Brak par, a licznik < minimum → ostrzeżenie:
  `f"Cookidoo: w planie {licznik} z {minimum} posiłków — brak więcej przepisów pasujących kcal i znajomością."`
- `cookidoo_min <= 0`: funkcja nic nie robi i NIE zużywa `rng` (plan identyczny jak dziś).
- `swap_session` i `swap_day`: gdy stary przepis jest `cookidoo`, a liczba posiłków Cookidoo po usunięciu
  wymienianych spadłaby poniżej minimum (`liczba - usuwane < cookidoo_min`), zawęź `cands` do `cookidoo`, o ile
  ta zawężona lista jest niepusta; inaczej zostaw wszystkie i dołóż ostrzeżenie
  `f"Po wymianie mniej niż {minimum} posiłków z Cookidoo (brak zamiennika z Cookidoo)."`
  Usuwane: `swap_session` — `len(days)`; `swap_day` — 1, albo 0 gdy porcja starego przepisu zostanie
  przeniesiona na kolejny dzień (obecna logika `moved`; wylicz ją przed wyborem kandydata, bez zmiany jej reguł).
  Ostrzeżenie o porzuconej porcji w `swap_day` zostaje.
- Dopisz jeden punkt o minimum Cookidoo do docstringu modułu.

### 2. Serwis i ustawienia
- `plan_service._candidate`: `cookidoo=r.source == "cookidoo"`.
- `plan_service.plan_config`: `cookidoo_min=settings.cookidoo_min_per_week` tylko gdy `"cookidoo" in settings.sources`
  i `settings.cookidoo_configured`; inaczej 0.
- `settings.py`: `cookidoo_min_per_week: int = 3`, w `load_settings` `_bounded(options, "cookidoo_min_per_week", 3, 0, 35)`.
- `config.yaml`: opcja `cookidoo_min_per_week: 3`, schema `int(0,35)` (obok pozostałych `cookidoo_*`).
  `translations/pl.yaml` i `en.yaml`: nazwa i opis (0 = wyłączone; liczone posiłki dzień × posiłek).
- `DOCS.md`: punkt opcji i jedno zdanie w sekcji „Cookidoo”. `CHANGELOG.md`: punkt w istniejącej sekcji 0.8.0.

### Testy (dopisać)
`test_planner.py` (pula ręczna albo `replace(c, cookidoo=True)` na kandydatach z POOL): minimum osiągnięte;
`cookidoo_min=0` → plan równy planowi z pulą bez flag (poza flagą); za mało kandydatów → ostrzeżenie z liczbami;
nieznajomy / poza kcal / odrzucony kandydat Cookidoo nie jest dobierany; zbyt krótkie `storage_days` nie jest
dobierane do dłuższego bloku; sesja odkrywania zachowana; `swap_session` i `swap_day` trzymają minimum, gdy jest
zamiennik, i ostrzegają, gdy go nie ma; `swap_day` z przeniesioną porcją nie wymusza Cookidoo.
`test_plan_service.py`: `plan_config` daje 0 bez loginu / bez źródła, wartość z opcji gdy skonfigurowane;
pula oznacza przepis `source="cookidoo"`. `test_config.py`: schema i zakres opcji.

DONE: ruff, format, mypy czyste; wskazane pliki testów zielone; raport z liczbą testów z pytest i listą plików.

NIE RÓB: commit/push; bump wersji; `plan_service.approve`/`undo`, zapis do Cookidoo, `shopping.py`, `store.py`
(to C3 / poza zakresem); sieć, `secret-run`, `~/.secrets`; zmiany istniejących asercji, żeby przeszły.
