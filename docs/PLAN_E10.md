# Dieta — szybsze zakładki (0.6.2) i „własne śniadanie” (E10)

Repo: `/config/addons/ha-dieta-app` (gałąź `main`, kod w `dieta/app/src/dieta`, testy `dieta/app/tests`, docs po polsku).
Pierwszy krok implementacji: skopiować ten plan do `docs/PLAN_E10.md`.

## Context

1. Zakładki ładują się długo. Pomiar na żywo w kontenerze `app_b969c720_dieta` (GET na `127.0.0.1:8099`, bez ingressu):
   Dziś 740 ms, Plan 720, Lista 720, Bilans 730, Kupujemy 1 210, **Katalog 2 800 ms i 1,15 MB HTML**, Profile 100.
   Przyczyny (cProfile na żywo, podmiana w osobnym procesie):
   - `queue_size()` (`web/kupujemy.py:141`, plakietka w menu, wołana na KAŻDEJ zakładce) → `review_queue()` → `store.mappings()`
     ładuje i opakowuje 10 438 wierszy: **~700 ms na każdą stronę**. Bez niej Dziś/Bilans/Plan/Lista = 26–40 ms.
   - `sync.stats()` (`sync.py:228`) czyta pełne `mappings()` + `purchases()` przy każdym żądaniu: ~500–700 ms (Kupujemy, Katalog, Lista, Plan).
   - Katalog: `store._recipe_rows` (`store.py:1246`) ładuje 3 927 przepisów + 41 645 linii (1,8 s), szablon renderuje wszystko (0,86 s).
2. Użytkownik często je własne śniadania (jajecznica, owsianka z dodatkami, szprotki). Dziś: udział śniadania 0% wyłącza slot
   globalnie, ale własnego posiłku nie da się wpisać (`realization.mark` wymaga zaplanowanego posiłku, `realization.py:163`),
   a „zamiennik” wymaga ręcznego kcal/makro.
   Decyzje usera: tryb **per osoba**; wpis przez **szablony „Moje śniadania” + składniki z gramami + opis tekstem przez LLM**;
   składniki własnych śniadań **nie** idą na listę zakupów; Katalog ze **stronicowaniem**.

## Część A — wydajność (Dieta 0.6.2, osobne wydanie, przed E10)

A1. `queue_size` jednym `COUNT` w SQL — nowa metoda `Store.count_review_queue()` odwzorowująca warunek `review_queue`
    (`pending` z nazwą, albo kod bez prefiksu `ing:` ze statusem rule/seed/ai i `durability IS NULL` z nazwą; dla `ing:`
    nazwa z `source_name`). `queue_size` używa jej zamiast `len(review_queue(...))`. Test parytetu: na fixture
    `count_review_queue() == len(review_queue())` (w `test_web_kupujemy.py`).
A2. Memo `stats()` po `data_version` + `today` — tym samym wzorcem co `build_context` (`shopping.py:133-147`, `store.py:584,599-606`).
    Jeden proces uvicorn, więc memo w procesie wystarczy (jak dziś).
A3. Katalog: stronicowanie 50/stronę (`?strona=N`, linki Poprzednie/Następne z zachowaniem filtrów przez istniejące `query()`
    w `web/catalog.py:66`), licznik „X–Y z Z”. Filtrowanie zostaje w Pythonie, ale `_recipe_rows` memo po `data_version`
    (dane przepisów zmieniają się tylko przy crawlu/decyzjach) i render tylko bieżącej strony. Test w `test_web_katalog.py`.
A4. Drobne, tylko jeśli po A1–A3 pomiar wciąż pokazuje: `person_name` N+1 (`names.py:11`) — jedno zapytanie na stronę.
    Indeksów i PRAGMA nie ruszam (zysk niezmierzony, ryzyko przy kopii zapasowej HA).

Cel: Dziś/Bilans/Plan/Lista < 100 ms, Kupujemy < 300 ms, Katalog < 400 ms (pomiar tym samym skryptem co wyżej).
Łańcuch: testy → `simplify` → `code-review` → `release` 0.6.2 → pomiar na żywo + Playwright zrzut Katalogu.
Rollback: Supervisor → poprzednia wersja 0.6.1 (brak migracji bazy w części A).

## Część B — „Własne śniadanie” (E10, roadmapa przez skill `roadmap`, wywiad `grill-me` przed kodem)

Kształt rozwiązania (do doprecyzowania w wywiadzie):

- **Tryb per osoba** w profilu: „Śniadanie: planowane / własne”. Migracja v13: kolumna `profile.own_breakfast INTEGER DEFAULT 0`.
  Planer (`planner.py:190 _enabled_slots`, `plan_service.plan_config`) pomija slot `breakfast` tylko dla tej osoby;
  sesje gotowania liczą porcje tylko dla osób z planowanym śniadaniem (gdy obie własne — slot znika jak przy 0%).
  Kcal śniadania osoby (`targets × pct`) zostaje jako **budżet** pokazywany w Dziś („~450 kcal na własne śniadanie”).
- **Wpis własnego posiłku w Dziś** dla slotu bez planu (zdjęcie wymogu planu z `realization.mark` dla statusu nowego typu
  `own`; `meal_log` ma już kcal/makro — CHECK statusu wymaga rozszerzenia w migracji):
  1. **Składniki + gramy/sztuki**: wybór z `ingredient_nutrition` (autouzupełnianie `<datalist>`, bez JS-frameworka),
     sztuki przez `piece_g` (np. jajka 55 g); kcal/makro z wartości na 100 g (`nutrition.py`).
     Brakujący składnik → istniejąca kaskada `nutrition_lookup.fill_ingredient_nutrition` (tabela → OFF → LLM).
  2. **„Moje śniadania” (szablony)**: tabele `own_meal(id, person_id NULL=wspólny, name)` i
     `own_meal_item(own_meal_id, ingredient_id, grams)`; zapis wpisu jako szablon; w Dziś przyciski szablonów + mnożnik porcji.
  3. **Opis tekstem przez LLM**: „2 jajka, łyżka masła, kromka chleba” → `llm_url` (ten sam klient co `lookup_llm`,
     `nutrition_lookup.py:285`) zwraca listę (składnik, gramy); formularz potwierdzenia ze składnikami do poprawy
     przed zapisem. Nazwy dopasowane do słownika przez `match.py`; brak dopasowania → kaskada wartości odżywczych.
- **Bilans** (`realization.day_log`/`week_balance`) liczy wpisy `own` jak zjedzone; nieuzupełnione własne śniadanie
  = „bez odpowiedzi” jak dziś.
- **Lista zakupów bez zmian** (decyzja usera) — `shopping.py` nie czyta `meal_log`.

Proponowane etapy (ostateczne w ROADMAP po wywiadzie): E10a migracja + tryb w profilu + planer;
E10b wpis składniki+gramy w Dziś + bilans; E10c szablony; E10d LLM; wydanie 0.7.0.
Rollback: kopia `dieta.db.pre-v13` przed migracją, wydanie 0.6.2.

## Weryfikacja

- `cd dieta/app && uv run pytest` (cały zestaw), `uv run ruff check`, `uv run mypy` — wg konwencji repo (`addon-conventions`).
- Pomiar na żywo po wydaniu: skrypt GET 3× na każdą zakładkę w kontenerze (jak w Context) — porównanie przed/po.
- Katalog: Playwright przez zalogowaną sesję albo `python -m http.server` z zapisanym HTML (Playwright-HA nie ma logowania ingressu).
- E10: test end-to-end w `test_web_dzis.py` (osoba z własnym śniadaniem: plan bez slotu, wpis 3 jaj + 10 g masła → kcal/makro
  zgodne z seedem, bilans dnia), parytet planera dla osoby z planowanym śniadaniem.
