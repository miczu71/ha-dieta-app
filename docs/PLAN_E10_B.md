# E10 — własne posiłki (Dieta 0.7.0)

Zastępuje część B z `PLAN_E10.md` tam, gdzie się różnią (wywiad 2026-12-01).

## Cel

Obie osoby jedzą własne rzeczy (jajecznica, owsianka, szprotki) i chcą je mieć w bilansie.
Sukces: jajecznica z szablonu to 2–3 kliknięcia z Dziś, a kcal i makro trafiają do bilansu dnia i tygodnia.

## Decyzje z wywiadu

1. Tryb „własny” ustawiany per osoba i **per posiłek** (każdy włączony slot).
2. Przy każdym zaplanowanym posiłku zamiennik tym samym formularzem; ręczne kcal zostaje jako opcja.
3. „Też dla drugiej osoby” z mnożnikiem porcji.
4. Szablony wspólne; jedna lista, najpierw szablony z danego slotu.
5. Nieznany składnik: wartości automatycznie (tabela → Open Food Facts → LLM), pokazane i poprawialne.
6. Wpis można edytować (formularz wypełniony zapisanymi składnikami).
7. Zmiana trybu działa od następnego wygenerowanego planu.
8. Brak wpisu w slocie własnym = „bez odpowiedzi” (Dziś, Bilans, poranne powiadomienie).
9. „Dodaj przekąskę”: **dowolnie dużo** w ciągu dnia, niezależnie od planu i slotów; bez budżetu i przypomnień,
   liczy się w bilansie.
10. Własne składniki nie idą na listę zakupów. Opis tekstem przez LLM zawsze do potwierdzenia.

## Założenia projektowe (do weta)

- Wpis w slocie własnym **nie wymaga** planu. Zamiennik zaplanowanego posiłku wymaga zatwierdzonego, jak dziś.
- „Bez odpowiedzi” dla slotów własnych liczy się tylko w tygodniach z zatwierdzonym planem (jak dziś).
- Okno edycji bez zmian: dziś i 7 dni wstecz.
- Budżet kcal slotu = cel osoby × udział slotu; pozostałe posiłki nie przejmują nadwyżki ani braku.
- Jeden wpis na (dzień, osoba, slot), może mieć wiele składników. Przekąski leżą osobno (bez slotu i limitu),
  mają ten sam formularz (składniki, szablony, opis), „też dla”, edycję i usuwanie; slot wyłączony w opcjach
  nie jest do tego potrzebny.
- Poprawka wartości na 100 g zapisuje się we **wspólnym** słowniku składników (`source='manual'`,
  `status='approved'`), więc wpływa też na szacunki przepisów z tym składnikiem.
- Wpis własny to `meal_log.status='substitute'` z `recipe_id IS NULL`; „pominięte” jak dziś. Dzięki temu
  `meal_log` nie wymaga przebudowy, a migracja v13 to same `CREATE TABLE`.

## Model danych (v13)

- `own_slot(person_id, slot, PK(person_id, slot))` — ustawienie profilu.
- `snack(id, day, person_id, title, kcal, protein, fat, carbs, updated_at)` i
  `snack_item(snack_id, pos, ingredient_id, amount, unit, grams)` — przekąski poza slotami.
- `meal_log_item(day, person_id, slot, pos, ingredient_id, amount, unit, grams, PK(day, person_id, slot, pos))`
  — `unit` to `g` albo `szt`; kasowane przy każdym nadpisaniu i usunięciu wiersza `meal_log`.
- `own_meal(id, name UNIQUE, slot, updated_at)`, `own_meal_item(own_meal_id, pos, ingredient_id, amount, unit)`.
- `BACKUP_BEFORE_VERSIONS` dostaje 13 → kopia `dieta.db.pre-v13`.

## Planer

`PersonTarget.own_slots: tuple[str, ...]`. `_fit` daje takiej osobie porcję `None`; slot, w którym wszystkie osoby
z celem mają „własny”, wypada jak slot z udziałem 0%; `evaluate` nie wlicza jego udziału w cel dnia tej osoby.
Zbiór jest zamrożony w `params_json` planu: wymiany i widok istniejącego planu czytają go stamtąd
(stare plany: pusty), a nie z profilu. Lista zakupów bez zmian w kodzie (porcja `None` liczy się jako 0).

## Etapy

Każdy etap: `wt new`, executor, `claimcheck`, `verifier`, commit na `main`, push, CI. Jedno wydanie 0.7.0 na końcu.
Test (wszystkie etapy): `cd dieta/app && uv run --extra dev pytest -q && uv run ruff check . && uv run ruff format --check . && uv run mypy`

### E10a — migracja v13, tryb w profilu, planer (ryzyko: migracja → `sonnet-worker`)

**Wykonawca** (w `dieta/app`): `src/dieta/store.py`, `planner.py`, `targets.py`, `plan_service.py`, `web/app.py`,
`web/templates/profiles.html`; testy `test_store.py`, `test_planner.py`, `test_plan_service.py`, `test_web.py`.

1. Migracja v13 (sześć tabel z „Model danych”), 13 w `BACKUP_BEFORE_VERSIONS`;
   `Store.own_slots(person_id)`, `Store.set_own_slots(person_id, slots)`.
2. `PersonTarget.own_slots` (domyślnie pusty), wypełniany w `build_targets`; planer wg sekcji „Planer”.
3. `plan_service`: `_apply` i `view` biorą `own_slots` z `params_json` planu; `generate` z profilu.
4. Profil: na karcie osoby sekcja „Własne posiłki” (pole wyboru na każdy włączony slot),
   `POST profile/{id}/wlasne`; działa także bez uzupełnionego profilu.

Seamy: `planner.generate/evaluate/swap_*` (jedna osoba z własnym śniadaniem; obie; parytet planu przy pustym
zbiorze); migracja na bazie v12 z danymi; `plan_service` — przełączenie po wygenerowaniu nie zmienia porcji
przy wymianie; HTTP zapis ustawienia.
DONE: testy zielone; przy pustym `own_slots` plan identyczny jak przed zmianą.
NIE RÓB: zmian w `shopping.py`, `realization.py`, przebudowy `meal_log`, bumpu wersji, commitów.

### E10b — wpis składniki + ilości, Dziś, bilans

**Wykonawca**: `src/dieta/own_meals.py` (nowy: logika), `store.py`, `realization.py`, `web/dzis.py`,
`web/templates/dzis.html`, `web/templates/wpis.html` (nowy), `web/static/app.css`;
testy `test_own_meals.py` (nowy), `test_realization.py`, `test_web_dzis.py`, `test_meal_log_store.py`, `test_push.py`.

1. `own_meals`: nazwa → składnik (`normalize_name` do istniejących, potem `NutritionSeed.find`), wartości
   z `ingredient_nutrition`, brak → `fill_ingredient_nutrition`; sztuki przez `piece_g`; suma kcal/makro.
2. Strona `GET/POST wpis?dzien&osoba&slot` (przekąska: `slot=przekaska`, edycja z `&id`): wiersze nazwa (`<datalist>`) + ilość + `g|szt`, „Więcej wierszy”,
   „Sprawdź” (podgląd z polami wartości na 100 g, bez zapisu do bazy), „Zapisz”. Bez JavaScriptu.
   Składnik bez wartości albo sztuka bez `piece_g` blokuje zapis i pokazuje pole do wpisania.
3. „Zapisz też dla …” z mnożnikiem (domyślnie 1,0).
4. Zapis w jednej transakcji: posiłek → `meal_log` (`substitute`, `recipe_id NULL`, tytuł z nazw składników) +
   `meal_log_item`; przekąska → `snack` + `snack_item` (nowy wiersz, przy edycji ten sam `id`).
5. Dziś: sloty własne z budżetem „~N kcal” i przyciskami Wpisz / Pominięte / Cofnij / Edytuj; przy
   zaplanowanym posiłku „Zamiennik” prowadzi do `wpis` (ręczne kcal zostaje w `<details>`); sekcja „Przekąski”
   z przyciskiem „Dodaj przekąskę” i listą wpisów dnia (edytuj, usuń) dla każdej osoby.
6. `realization`: wpisy bez planu i przekąski widoczne w Dziś i sumowane w bilansie dnia i tygodnia; `_unanswered` obejmuje sloty własne
   z `params_json` zatwierdzonego planu, tylko włączone.

Seamy: HTTP — 3 szt. jajek + 10 g masła → kcal/makro zgodne z seedem, widoczne w Dziś i Bilansie;
`unanswered_for` ze slotem własnym; edycja nadpisuje składniki; dwie przekąski jednego dnia sumują się,
usunięcie jednej zostawia drugą; okno edycji (także dla przekąsek); `shopping` bez zmian po wpisie.
DONE: scenariusz jajecznicy przechodzi w teście HTTP; zrzut Dziś i `wpis` obejrzany (szerokość telefonu).
NIE RÓB: szablonów, LLM-owego opisu, zmian w planerze i `shopping.py`, bumpu wersji, commitów.

### E10c — szablony „Moje posiłki”

**Wykonawca**: `store.py`, `own_meals.py`, `web/dzis.py`, `web/templates/dzis.html`, `wpis.html`, `app.css`;
testy `test_own_meals.py`, `test_web_dzis.py`.

1. Na `wpis`: „Zapisz jako szablon” z nazwą (ta sama nazwa nadpisuje).
2. W Dziś i na `wpis`: lista szablonów (najpierw z tego slotu, dla przekąski najpierw przekąskowe), mnożnik porcji, jedno dotknięcie zapisuje wpis
   (z Dziś: otwarcie listy + wybór = 2 kliknięcia).
3. Usuwanie szablonu z listy na `wpis`; edycja = wczytaj, popraw, zapisz pod tą samą nazwą.

Seamy: HTTP — zapis szablonu, wpis jednym POST-em z mnożnikiem, kolejność wg slotu, usunięcie nie rusza dziennika.
DONE: testy zielone. NIE RÓB: LLM, migracji, bumpu wersji, commitów.

### E10d — opis tekstem przez LLM, wydanie 0.7.0

**Wykonawca**: `own_meals.py`, `web/dzis.py`, `wpis.html`; testy `test_own_meals.py`, `test_web_dzis.py`.

1. Pole „Opisz posiłek” (maks. 300 znaków) → `llm_ask_from(settings, prompt)` → lista `{skladnik, gramy}`
   → wypełnia wiersze formularza; zapis tylko przez „Zapisz”.
2. Odpowiedź walidowana (liczby skończone, zakresy, maks. 20 pozycji); brak LLM w opcjach → pole ukryte;
   błąd LLM → komunikat, wpisane dane zostają.

Seamy: atrapa `ask` — poprawna, śmieciowa, `None`; nic nie zapisuje się bez „Zapisz”.
DONE: testy zielone. NIE RÓB: zmian modelu danych, commitów.

Po etapie (robię sam): `simplify` → `code-review` (+ silent-failure, testy, security) → `release` 0.7.0 →
na żywo: kopia `dieta.db.pre-v13` istnieje, Dziś/Profile/`wpis` działają, próbny wpis i „Cofnij”, czasy zakładek
jak po 0.6.2.

## Rollback

Supervisor → 0.6.2 i przywrócenie `dieta.db.pre-v13` (tracone są zapisy od aktualizacji).
