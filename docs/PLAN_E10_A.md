# Etap A — wydajność (0.6.2)

Punkt odniesienia (GET w kontenerze, 2026-12-01): Dziś 740 ms, Plan 720, Lista 720, Bilans 730, Kupujemy 1210,
Katalog 2800 ms / 1,15 MB, Profile 100.

## Wykonawca

Pliki (w `dieta/app`): `src/dieta/store.py`, `src/dieta/sync.py`, `src/dieta/web/kupujemy.py`,
`src/dieta/web/catalog.py`, `src/dieta/web/templates/katalog.html`, `tests/test_web_kupujemy.py`,
`tests/test_sync_catalog.py` albo `tests/test_sync.py`, `tests/test_web_katalog.py`.

1. `Store.count_review_queue() -> int`: jeden `SELECT COUNT(*)` z `mapping` LEFT JOIN `purchase` p (po code)
   LEFT JOIN `ingredient` i (po ingredient_id), warunek identyczny z `web/kupujemy.review_queue`:
   (status='pending' AND (p.name IS NOT NULL OR (substr(m.code,1,4)='ing:' AND COALESCE(m.source_name,'')<>'')))
   OR (substr(m.code,1,4)<>'ing:' AND m.status IN ('rule','seed','ai') AND i.durability IS NULL AND p.name IS NOT NULL).
   Prefiks bierz z tej samej stałej co `ING_PREFIX`, jeśli da się bez cyklu importów.
   `queue_size` używa go zamiast `len(review_queue(store))`; `review_queue` zostaje bez zmian.
2. `sync.stats()`: memo w `store.cache["stats"]`, klucz `(store.data_version, today, shelf_days)` —
   wzorzec `shopping.build_context`. Zwracaj nową listę (kopię), nie obiekt z cache.
3. Katalog (`GET /katalog`): parametr `strona` (od 1; śmieć lub poza zakresem → przycięcie), 50 przepisów na stronę.
   Posortowana lista po filtrach memoizowana w `store.cache["katalog"]`, klucz (data_version, today, filtry).
   Szablon: nagłówek „Przepisy · X–Y z Z” (przy zerze bez zakresu), nawigacja „Poprzednie”/„Następne” pod listą,
   linki `katalog?…&strona=N` z zachowaniem filtrów (adresy względne, ingress). Zmiana filtrów zaczyna od 1.
   Polubienie/odrzucenie z listy wraca na tę samą stronę. Istniejące klasy CSS; nowy CSS tylko, gdy konieczny.
4. `CHANGELOG.md` i wersję zostaw (robi wydanie).

Seamy testów: `Store.count_review_queue` vs `review_queue` (parytet na danych obejmujących: pending z zakupem,
pending `ing:` bez zakupu z source_name, pending bez nazwy, rule/seed/ai bez trwałości, z trwałością, excluded);
`stats()` — drugi odczyt bez zapisu nie woła `store.mappings`, po zapisie liczy od nowa; HTTP `/katalog` —
120 przepisów → strona 1 ma 50, strona 3 ma 20, filtr zachowany w linkach, `strona=abc` i `strona=99` działają.

Test: `cd dieta/app && uv run pytest -q && uv run ruff check . && uv run ruff format --check . && uv run mypy`

DONE: testy i lintery zielone; `queue_size` nie woła `mappings()`; `/katalog` renderuje maks. 50 przepisów.
NIE RÓB: migracji, indeksów, PRAGMA, zmian w planerze/shopping, bumpu wersji, commitów, formatowania sąsiedniego kodu.
