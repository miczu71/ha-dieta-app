# E14 — wyszukiwanie w Cookidoo: ręczne (A) i celowany nocny import (B)

W kolejce po E13 (niezależne od E12). Decyzja usera 2026-12-02: warianty A + B; wariant C (planer szuka na żywo)
odrzucony — wolne i kruche przy nieoficjalnym API.

## Kontekst (stan 0.8.0)
- Nocny import (`sources/cookidoo.py`): kolekcje własne, kolekcje serwisu, wyszukiwanie po 7 stałych kategoriach bez
  frazy; szczegóły tylko nowych przepisów, limit `cookidoo_daily_limit` (40).
- Planer czyta wyłącznie lokalny katalog; `/katalog` ma filtry, bez wyszukiwania w Cookidoo.
- `cookidoo-api` `search_recipes` przyjmuje m.in. `query`, `ingredients`, `exclude_ingredients`, `categories`, `ratings`,
  `total_time`, `difficulty`, `page`; wynik to tylko id, nazwa, obrazki, URL (kcal i składniki dopiero ze szczegółów).

## Etapy

**E14a — sonda na żywym koncie (tylko odczyt, bramka).** Jak działają `query`, `ingredients` (nazwy PL, forma, AND czy OR),
`exclude_ingredients`, `ratings`, `total_time`, stronicowanie z filtrami. Skrypt w `~/dev/dieta-spike/scripts/`,
`secret-run cookidoo`, kilkanaście zapytań z odstępem ≥1 s. NO-GO dla filtra = B bez tego filtra.

**E14b — A: „Szukaj w Cookidoo” w Katalogu.** Pole frazy → lista trafień (nazwa, miniatura, link, „już w katalogu”);
„Dodaj” pobiera szczegóły i zapisuje przepis tą samą ścieżką co import (parse, mapowanie składników, metadane).
Bez wyszukiwania podczas pisania — tylko na przycisk. Widoczne tylko przy skonfigurowanym koncie; błąd i blokada
logowania jako baner.

**E14c — B: celowany nocny import.** Część wyszukiwań pod składniki z domu, z filtrem oceny i wykluczeniami;
przeglądanie kategorii zostaje jako reszta (różnorodność). Ten sam limit dzienny, kolekcje własne nadal pierwsze.

**Wydanie** po E14c (łańcuch z CLAUDE.md).

## Do rozstrzygnięcia przed kodem (krótki wywiad na starcie E14)
- A: czy „Dodaj” liczy się do dziennego limitu; czy dodany ręcznie dostaje od razu serce (preferencja planera).
- B: które składniki sterują wyszukiwaniem (najczęstsze w domu / kończący się termin), skąd wykluczenia,
  próg oceny, proporcja celowane : kategorie.

## Ryzyka
- Nieoficjalne API i ryzyko blokady konta: ręczne akcje z tym samym odstępem i licznikiem błędów co import.
- Ręczne „Dodaj” równolegle z nocnym importem (brak wspólnej blokady — znane z E11).

## Rollback
Poprzednia wersja przez Supervisor; bez zmian schematu w planie (jeśli E14a/wywiad to zmieni — dopisać tutaj).

## Stan
- 2026-12-02: zapisane w kolejce; nic nie zaimplementowane.

2026-12-02: realizowane razem w wydaniu 0.10.0 — patrz `docs/ROADMAP_0.10.0.md`.
