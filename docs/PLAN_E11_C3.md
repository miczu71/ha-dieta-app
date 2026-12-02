# PLAN E11/C3 — zapis do Cookidoo przy Zatwierdź/Cofnij

Cel: po „Zatwierdź” przepisy Cookidoo z planu są w kalendarzu „Mój tydzień” (dzień gotowania), a brakujące
składniki z listy zakupów jako dodatkowe pozycje; ponowne zatwierdzenie i „Cofnij” aktualizują. Ruszamy
WYŁĄCZNIE pozycje zapisane w `cookidoo_push`. Zapisy tylko po kliknięciu: Zatwierdź, Cofnij, „Wyślij ponownie”.
Regeneracja i wymiana nic nie wysyłają — pokazują baner.

## Wykonawca
Paczka jedna, ryzyko (zapis na koncie użytkownika) → `sonnet-worker`. TDD, bez sieci (fałszywy klient/API).
Katalog testów: `dieta/app`. Testy na pierwszym planie, w porcjach < 170 s:
`export PATH=$HOME/.local/bin:$PATH; uv run --extra dev ruff check . && uv run --extra dev ruff format --check . && uv run --extra dev mypy`
`uv run --extra dev pytest -q -p no:cacheprovider tests/test_cookidoo_client.py tests/test_cookidoo_push.py tests/test_web_plan.py tests/test_plan_service.py`
API biblioteki (tylko czytać): `/home/claude/dev/dieta-spike/.venv-cookidoo/lib/python3.12/site-packages/cookidoo_api/`.

### 1. `cookidoo.py` — metody klienta (przez istniejące `_call`: odstępy, logowanie, abort, bez sekretów)
- `calendar_week(day) -> dict[date, set[str]]`: `get_recipes_in_calendar_week`; klucz = `date.fromisoformat(d.id)`
  (id nieparsowalne → błąd, nie ciche pominięcie), wartość = id przepisów dnia (`recipes` + `customer_recipe_ids`).
- `calendar_add(day, recipe_ids)`, `calendar_remove(day, recipe_id)`.
- `item_ids() -> set[str]` (`get_additional_items`), `add_items(names) -> list[str]` (id z odpowiedzi
  `add_additional_items`), `remove_items(ids)`.
- NIGDY `clear_shopping_list` ani metod usuwających przepisy/kolekcje.

### 2. `store.py` (tabela `cookidoo_push` już istnieje, bez nowej migracji)
`cookidoo_pushes(week) -> list[CookidooPush]`, `add_cookidoo_push(...)`, `delete_cookidoo_push(ids)`.
Calendar: `kind='calendar'`, `cookidoo_id`=id przepisu Cookidoo, `recipe_id`=lokalne id (tekst), `date`=ISO.
Item: `kind='item'`, `cookidoo_id`=id pozycji, `recipe_id`/`date` NULL.

### 3. Nowy `cookidoo_push.py`
`CookidooPusher(store, settings, client_factory, *, today=date.today)`; jeden `threading.Lock` na instancję.
- `sync(week, *, push: bool)`:
  1. Usuwanie naszych: kalendarz — tylko wiersze z `date >= dziś` (przeszłe zostają, wpis i wiersz); pozycje —
     wszystkie z tygodnia. Najpierw odczyt (`calendar_week`, `item_ids`): obecne usuń w Cookidoo, nieobecne
     (user skasował sam) tylko usuń wiersz. Wiersz kasowany dopiero po udanym usunięciu.
  2. Gdy `push` i plan `approved` i tydzień niemin.: kalendarz — dla sesji z przepisem `source='cookidoo'`
     i datą `week + start_day >= dziś`: przed dodaniem `calendar_week`; przepis już obecny w tym dniu = wpis
     użytkownika → nie dodawać i NIE zapisywać. Wiersz zapisywany po każdym udanym dniu.
     Pozycje — `shopping.shopping_list(...)`, linie `to_buy` + `unpriced` (nie `at_home`), nazwa
     „<Nazwa> — <ilość>” (ilość jak na ekranie Lista; wyciągnij wspólny helper, nie kopiuj; bez ilości sama
     nazwa). Przed dodaniem `item_ids()`; zapisuj tylko zwrócone id, których przed dodaniem nie było.
     Pusta lista → bez wywołania.
  3. Sukces: meta `cookidoo_push_sig:<week>` = podpis sesji planu (posortowane (slot, start_day, days,
     recipe_id)) gdy wypchnięto, w przeciwnym razie skasuj; skasuj `cookidoo_push_error:<week>`.
  4. `CookidooError` (każdy) → meta błędu = jego komunikat (bezpieczny), sygnatura skasowana. Inny wyjątek →
     meta błędu „nieoczekiwany błąd (<Typ>)”, `log.error` z samą nazwą typu. `sync` nie rzuca.
     Gdy nie ma nic do usunięcia ani do wysłania — nie twórz klienta (zero logowań).
- `submit(week, *, push)`: oznacza tydzień „w toku” (synchronicznie, przed odpowiedzią) i zwraca funkcję bez
  argumentów dla `BackgroundTasks`; po zakończeniu zdejmuje oznaczenie (`finally`, licznik na tydzień).
- `status(week) -> PushStatus | None`: None gdy brak loginu. Stany: `sending`; `error` (z komunikatem);
  `pending` (plan approved, tydzień niemin., sygnatura brak/inna); `stale` (plan nie-approved, są wiersze z
  datą >= dziś lub pozycje); `ok` (approved, sygnatura zgodna); inaczej None. Błąd ma pierwszeństwo przed
  pending/stale.
- `enabled` = `settings.cookidoo_configured`. Bez loginu `submit` nic nie robi.

### 4. Web (`web/plan.py`, `web/app.py`, `templates/plan.html`)
- `create_app(..., cookidoo_pusher=None)`; domyślny buduje klienta jak `pipeline.default_crawl_runner`
  (nowy `CookidooClient` na każdy sync, jako context manager).
- `POST /plan/zatwierdz`: po `svc.approve` z notice APPROVED → `submit(week, push=True)` w `BackgroundTasks`.
- `POST /plan/cofnij`: po `svc.undo`: notice UNDONE → `submit(week, push=True)` (sync sam wypchnie tylko gdy
  przywrócony plan jest approved); NOTHING_TO_UNDO, a są nasze wiersze → `submit(week, push=False)` i osobny
  tekst „Nie ma czego cofnąć w planie; usuwam pozycje Diety z Cookidoo.”; inaczej bez zmian.
  `plan_service` pozostaje bez I/O sieciowego (zaczep w routerze).
- `POST /plan/cookidoo` („Wyślij ponownie”, pole `tydzien`): `submit(week, push=True)`, redirect na plan.
- Generuj i wymień: bez wywołań.
- `plan.html`: baner wg stanu (istniejące klasy `dz-ok`/`dz-err`/`dz-sub`, bez nowego CSS o ile się da):
  sending „Wysyłam do Cookidoo… odśwież za chwilę.”; error „Nie zapisano do Cookidoo: …” + przycisk
  „Wyślij ponownie”; pending „Ten plan nie jest jeszcze w Cookidoo.” + przycisk; stale „W Cookidoo została
  poprzednia wersja planu. Zatwierdź, żeby ją zaktualizować.”; ok „Plan jest w Cookidoo.”
- `DOCS.md` (sekcja Cookidoo) i `CHANGELOG.md` (istniejąca sekcja 0.8.0).

### Testy (seamy: fałszywe API biblioteki dla klienta; fałszywy klient dla pushera i web)
Zatwierdzenie → kalendarz na dzień gotowania i pozycje; drugi sync nie dubluje; cofnięcie usuwa tylko nasze;
cudze pozycje i cudzy wpis tego samego przepisu w tym dniu nietknięte; pozycja skasowana przez usera → wiersz
znika bez błędu; błąd w połowie → zapisane wiersze zostają, komunikat w meta, ponowienie kończy bez dubli;
przeszłe dni nietknięte; przeszły tydzień nic nie wysyła; bez loginu zero wywołań; stany `status`; trasy web
(approve/cofnij/ponów) i brak wywołań przy generuj/wymień; błąd klienta nie daje 500.

DONE: ruff, format, mypy czyste; wskazane testy zielone; raport: lista plików i liczba testów z pytest.

NIE RÓB: commit/push; bump wersji; nowa migracja; prawdziwa sieć, `secret-run`, `~/.secrets`; zmiany
`planner.py`; zmiany istniejących asercji, żeby przeszły.
