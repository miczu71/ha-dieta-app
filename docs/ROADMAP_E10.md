# ROADMAP: szybsze zakładki (0.6.2) i „własne śniadanie” (E10)

Plan ogólny: `PLAN_E10.md`. Kroki wykonawcze: etap A `PLAN_E10_A.md`, E10a–E10d `PLAN_E10_B.md`
(zatwierdzony 2026-12-01; zgoda obejmuje wszystkie etapy i wydanie 0.7.0).

| Etap | Treść | Stan |
|---|---|---|
| A | wydajność zakładek, stronicowanie Katalogu, wydanie 0.6.2 | zrobione: 0.6.2 (`389a346`), na żywo 2026-12-01 |
| E10-0 | wywiad `grill-me`, `PLAN_E10_B.md` | zrobione 2026-12-01 |
| E10a | migracja v13, „własne” per osoba i posiłek, planer | zrobione 2026-12-01 (`c2d1b5d`): 864 testy, verifier APPROVE, CI zielone |
| E10b | formularz składników, własne posiłki i przekąski w Dziś, bilans | czeka |
| E10c | szablony „Moje posiłki” | czeka |
| E10d | opis tekstem przez LLM, wydanie 0.7.0 | czeka |

Rollback: A — powrót do 0.6.1 (bez migracji bazy). E10 — kopia `dieta.db.pre-v13` i powrót do 0.6.2.

Otwarte po etapie A (drobne): link „← Katalog” z widoku przepisu wraca na stronę 1 z domyślnymi filtrami;
pierwsze wejście w Katalog po zapisie w bazie nadal liczy wszystkie przepisy.

## Wynik etapu A (2026-12-01)

848 testów, CI zielone (padało od 0.6.1 na formacie `catalog_map.py`). Pomiar w kontenerze, ms (kolejne wejście /
pierwsze po restarcie): Dziś 120/416, Plan 100/331, Lista 90/224, Bilans 105/229, Kupujemy 95/664,
Katalog 160/1545 i 96 KB zamiast 1,15 MB. Cele spełnione poza: pierwsze wejścia, a Dziś i Bilans ~105–130 ms
zamiast < 100 ms.

## Po E10a (dla kolejnych etapów)

- `meal_log_item` kasuje kod (`_delete_meal_log_items` w `set_meal_log` i `clear_meal_log`): przy zapisie
  ze składnikami wstawiać je po tym kasowaniu, w tej samej transakcji (E10b).
- `own_meal.slot` bez CHECK (szablony przekąsek w E10c); `own_meal_item` bez `grams`, więc „szt” liczy się
  z bieżącego `piece_g`.
- `params_json` planu ma osobny klucz `own_slots`; „Cofnij” przywraca też ten zbiór.
- Do sprawdzenia w przeglądzie końcowym: wygląd sekcji „Własne posiłki” w Profilach (tylko test HTTP).
