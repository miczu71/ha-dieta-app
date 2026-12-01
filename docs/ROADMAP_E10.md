# ROADMAP: szybsze zakładki (0.6.2) i „własne śniadanie” (E10)

Plan ogólny: `PLAN_E10.md`. Kroki wykonawcze etapu A: `PLAN_E10_A.md`.

| Etap | Treść | Stan |
|---|---|---|
| A | wydajność zakładek, stronicowanie Katalogu, wydanie 0.6.2 | wydane, weryfikacja na żywo |
| E10-0 | wywiad `grill-me` o własnym śniadaniu, `PLAN_E10_B.md` | czeka |
| E10a | migracja v13, tryb śniadania per osoba, planer | czeka |
| E10b | wpis składniki + gramy w Dziś, bilans | czeka |
| E10c | szablony „Moje śniadania” | czeka |
| E10d | opis tekstem przez LLM, wydanie 0.7.0 | czeka |

Rollback: A — powrót do 0.6.1 (bez migracji bazy). E10 — kopia `dieta.db.pre-v13` i powrót do 0.6.2.

Otwarte po etapie A (drobne): link „← Katalog” z widoku przepisu wraca na stronę 1 z domyślnymi filtrami;
pierwsze wejście w Katalog po zapisie w bazie nadal liczy wszystkie przepisy.
