# ROADMAP: szybsze zakładki (0.6.2) i „własne śniadanie” (E10)

Plan ogólny: `PLAN_E10.md`. Kroki wykonawcze: etap A `PLAN_E10_A.md`, E10a–E10d `PLAN_E10_B.md`
(zatwierdzony 2026-12-01; zgoda obejmuje wszystkie etapy i wydanie 0.7.0).

| Etap | Treść | Stan |
|---|---|---|
| A | wydajność zakładek, stronicowanie Katalogu, wydanie 0.6.2 | zrobione: 0.6.2 (`389a346`), na żywo 2026-12-01 |
| E10-0 | wywiad `grill-me`, `PLAN_E10_B.md` | zrobione 2026-12-01 |
| E10a | migracja v13, „własne” per osoba i posiłek, planer | zrobione 2026-12-01 (`c2d1b5d`): 864 testy, verifier APPROVE, CI zielone |
| E10b | formularz składników, własne posiłki i przekąski w Dziś, bilans | zrobione 2026-12-01 (`c2c2387`): 910 testów, verifier APPROVE po 1 REJECT, CI zielone |
| E10c | szablony „Moje posiłki” | zrobione 2026-12-01 (`a3d555a`): 929 testów w worktree + 72 po poprawce, verifier REJECT (1 z 2 zarzutów trafny), CI zielone |
| E10d | opis tekstem przez LLM | zrobione 2026-12-01 (`2ec258a`): 970 testów, verifier APPROVE, CI zielone |
| E10-wydanie | simplify, code-review, wydanie 0.7.0, weryfikacja na żywo | zrobione 2026-12-01: 0.7.0 (`4e23016`), 975 testów, CI zielone, na żywo |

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

## Po E10b

- Logika w `own_meals.py`, strona `wpis` (`web/dzis.py`, `wpis.html`); lookup wstrzykiwany (`default_filler`).
- Pierwsze „Zapisz” składnika bez wartości w bazie pokazuje tylko podgląd, drugie zapisuje.
- Poprawka dowolnego pola (też samej wagi sztuki) daje wierszowi słownika `manual`/`approved`; liczby
  nietknięte zostają dokładne.
- Do przeglądu końcowego: lookup (OFF co ≥6 s, LLM) działa w trakcie żądania i powtarza się przy każdym
  wysłaniu, gdy nic nie znalazł; `seed.find` dopasowuje po frazie (nowa nazwa może trafić w inny składnik
  z tabeli); `MAX_MACRO` nie jest sprawdzany dla sum wpisu; odstęp nad pierwszym nagłówkiem karty posiłków
  (stary styl). Zrzuty Dziś i `wpis` (390 px) obejrzane — układ poprawny.

## Po E10c

- Szablon = nazwa (porównywana `casefold`), slot i pozycje bez wartości; wpis z szablonu (`POST dzis/szablon`)
  używa `om.no_fill` (bez sieci) i nie zapisuje do słownika; tytuł wpisu = nazwa szablonu.
- Gdy wpis z szablonu się nie uda, strona `wpis` ma wiersze przemnożone i pustą nazwę szablonu (poprawka po
  verifierze); „Zapisz” da wtedy tytuł z nazw składników.
- Przegląd końcowy: obejrzeć zrzuty 390 px sekcji „Z szablonu” (Dziś i `wpis`) — nie były oglądane; zły mnożnik
  daje ogólne „Nieprawidłowe żądanie”; testy nie sprawdzają osobno każdego z trzech miejsc `<details>` w Dziś.

## Po E10d i simplify (przed wydaniem)

- Zrzuty 390 px (Dziś „Z szablonu”, `wpis` z polem opisu i szablonami) obejrzane 2026-12-01 — układ poprawny.
- Do code-review: lookup w trakcie żądania (OFF co ≥6 s, do 20 nieznanych składników); Dziś renderuje listę
  szablonów w każdym pickerze (rośnie z liczbą szablonów); `make_llm_ask` po cichu pomija nie-obiekty
  z odpowiedzi (nie liczą się do „Pominięto”); przy 20 wypełnionych wierszach „opisz” i tak woła LLM.
- Pominięte w simplify (zmiana zachowania albo zakres): `mark` przez `entry_target`; błąd `dzis/szablon` przez
  przekierowanie zamiast `root`; indeks `snack(day)`.
- `CHANGELOG.md` bez wpisu 0.7.0 (dopisać przy wydaniu).

## Wynik E10 (2026-12-01)

- Po przeglądach (`4b2344e`): nazwa składnika dopasowywana tylko dokładnie (odstępstwo od `PLAN_E10_B.md`: bez
  dopasowania frazowego z tabeli), niepewne wartości jako `pending`, brak „też dla” przy edycji przekąski, push
  przy samych slotach własnych, separator w Planie.
- Na żywo: baza v13, `dieta.db.pre-v13` (v12, quick_check ok), próbna przekąska zapisana i usunięta.
  W kontenerze, kolejne wejście, ms: Dziś ~123, Plan ~107, Lista ~91, Bilans ~110, Katalog ~165.
- Nie sprawdzone na żywo: plan z własnymi slotami i „Cofnij” planu (brak planu na ten tydzień), opis przez LLM.

Otwarte (drobne):
- Profile, 390 px: sekcja „Własne posiłki” rozkłada tekst i pola w dwóch kolumnach (czytelne, ale krzywe).
- Lookup OFF/LLM w trakcie żądania (bez limitu łącznego czasu, odstęp OFF nie działa między żądaniami).
- Szablon o tej samej nazwie nadpisywany także z innego slotu; edycja wpisu z szablonu gubi tytuł.
- Wyczyszczona waga sztuki jest ignorowana; pominięte pozycje opisu bez nazw; usunięta w tle przekąska → 500.

