# PLAN E11/C1 — klient Cookidoo, konto, źródło w katalogu

Cel: po włączeniu `cookidoo` w `sources` i wpisaniu loginu nocny crawl (i „Odśwież teraz”) dodaje do katalogu
przepisy z Cookidoo z kcal ze źródła. Bez loginu źródło jest cicho pomijane. Planer i zapis do Cookidoo to C2/C3.

## Fakty o API (`cookidoo-api==0.18.4`, sondy C0 i C1)
- `get_localization_options(country="pl", language="pl")` (nie `pl-PL`).
- Sesja: `aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))`.
- `Cookidoo(session, CookidooConfig(localization=…, email=…, password=…), on_auth_data_update=cb)`; `login()`,
  `apply_auth_data(CookidooAuthData(access_token, refresh_token, expires_at))`. `refresh()` zmienia
  refresh_token → zapisywać w callbacku. Biblioteka odświeża sama przed zapytaniem.
- Złe hasło: `CookidooAuthException`. Komunikaty wyjątków biblioteki mogą zawierać tokeny/adresy.
- `search_recipes(categories=<id>, languages="pl", page=N)`: `page` od 0, zawsze 20 pozycji, `total` bezużyteczne,
  zapytanie bez `query` działa. Wyniki w `.recipes` (`.id`).
- `count_custom_collections()`/`count_managed_collections()` → `(liczba, stron)`;
  `get_custom_collections(page)`/`get_managed_collections(page)` → `[collection.chapters[].recipes[].id]`.
- `get_recipe_details(id)` → dataclass: `id, name, url, image, serving_size, total_time` (sekundy), `categories[].name`,
  `ingredients[] {id,name,description}`, `nutrition_groups[].recipe_nutritions[] {quantity, unit_notation,
  nutritions[] {number,type,unittype}}`.
  - `quantity==1` i `unit_notation` ∈ porcję/sztukę/kawałek: wartości na jednostkę, `serving_size` = liczba jednostek.
  - `quantity==100`, `unit_notation=="g"`: `kcal=None` (i makro None), tylko `kcal_100g`.
  - inne: bez kcal.
  - typy: `kcal`, `protein`, `fat`, `carb2` (węglowodany).
- Składnik: `name` w dopełniaczu, bywa z dopiskiem po przecinku; `description` = ilość: „600 g”, „0.5 łyżeczki”,
  „100 - 120 g”, „1”, "".
- Przykładowe dane (tylko do czytania, NIE kopiować do repo): `/home/claude/dev/dieta-spike/data/c0_cookidoo.json`.
  Źródło biblioteki: `/home/claude/dev/dieta-spike/.venv-cookidoo/lib/python3.12/site-packages/cookidoo_api/`.
  Fixtures w testach pisać ręcznie, zmyślone („Zupa A”).

## Wykonawca
Paczka jedna, „ryzyko” (migracja, sekrety) → `sonnet-worker`. TDD. Katalog testów: `dieta/app`.

Test: `ruff check . && ruff format --check . && mypy && timeout 580 uv run --extra dev pytest -q`

### 1. Zależność
`dieta/requirements.txt`: `cookidoo-api==0.18.4`; `dieta/app/pyproject.toml` dependencies: `cookidoo-api==0.18.4`;
`uv lock` w `dieta/app`.

### 2. Ustawienia
`settings.py`: `KNOWN_SOURCES` + `"cookidoo"` (na końcu); pola `cookidoo_email: str = ""`,
`cookidoo_password: str = field(default="", repr=False)`, `cookidoo_daily_limit: int = 40` (zakres 1–200);
`cookidoo_configured` (property: oba niepuste). `config.yaml`: `sources` options i schema `list(…|cookidoo)`,
`cookidoo_email: ""` (`str?`), `cookidoo_password: ""` (`password?`), `cookidoo_daily_limit: 40` (`int(1,200)`).
`translations/pl.yaml` i `en.yaml` (nowe opcje + opis `sources`). `DOCS.md`: krótki akapit o Cookidoo
(nieoficjalne API, subskrypcja, włączenie przez `sources` + login). `CHANGELOG.md`: nowa sekcja `0.8.0` (po polsku),
**bez** zmiany numeru wersji w `config.yaml`/`pyproject.toml`/`__init__`. Jeśli test wymaga zgodności CHANGELOG z
wersją — pomiń CHANGELOG i napisz to w raporcie.

### 3. Baza (`store.py`)
Migracja 14 (tylko nowe tabele), `BACKUP_BEFORE_VERSIONS` + 14 (i komentarz):
```sql
CREATE TABLE cookidoo_account (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    email TEXT NOT NULL, token_json TEXT,
    status TEXT NOT NULL CHECK(status IN ('ok','auth_error')),
    last_error TEXT, blocked_day TEXT
);
CREATE TABLE cookidoo_push (
    id INTEGER PRIMARY KEY,
    week_start TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('calendar','item')),
    cookidoo_id TEXT NOT NULL, recipe_id TEXT, date TEXT
);
```
Metody tylko dla `cookidoo_account` (odczyt, zapis, czyszczenie blokady); `token_json` poza `repr` dataclassy.
`cookidoo_push` bez metod (C3). Zaktualizuj asercje `user_version == 13` w testach na 14; test kopii `pre-v14`.

### 4. `dieta/cookidoo.py` — synchroniczna fasada
- `CookidooError(FetchError)` z bezpiecznym komunikatem (tylko własny tekst po polsku + nazwa typu wyjątku);
  zawsze `raise … from None`. Nigdy `str(exc)` biblioteki w komunikacie ani logu.
- `CookidooAbort(CookidooError)`: przerwij przebieg (blokada logowania albo 3 kolejne nieudane zapytania).
- `CookidooClient(store, email, password, *, today, api_factory=…, sleep=time.sleep, clock=time.monotonic)`;
  context manager. Jedna pętla asyncio i jedna sesja na cały przebieg (nie `asyncio.run` na każde zapytanie);
  `close()` zamyka sesję i pętlę. Logowanie leniwie, przy pierwszym zapytaniu.
- Token: zapisany token dla tego samego e-maila → `apply_auth_data`; inny e-mail → token ignorowany. Brak tokenu →
  `login()`. `CookidooAuthException` przy zapytaniu z zapisanym tokenem → jedna próba `login()` i powtórka.
- Nieudany `login()` (Auth albo Parse) → status `auth_error`, `blocked_day = today`, `CookidooAbort`. Gdy
  `blocked_day == today` dla tego e-maila: `CookidooAbort` bez żadnego ruchu w sieci. Inny dzień → próbuj. Udane
  logowanie/zapytanie → status `ok`, czyści błąd. Błąd sieci przy logowaniu nie blokuje doby.
- `on_auth_data_update` zapisuje token; sam łapie wyjątki zapisu i loguje tylko typ (biblioteka logowałaby traceback).
- Logger `cookidoo_api` ustawiony na `CRITICAL` (jego debug/warning mogą ujawnić dane logowania).
- Odstęp ≥1 s między wywołaniami biblioteki (przez `sleep`/`clock`).
- Metody: `custom_recipe_ids() -> list[str]`, `managed_recipe_ids() -> list[str]` (maks. 10 stron każda),
  `search_ids(category_id: str, page: int) -> list[str]`, `details(recipe_id: str) -> dict` (`dataclasses.asdict`).

### 5. `dieta/sources/cookidoo.py`
- Typuj klienta przez `Protocol` (konektor nie importuje aiohttp). `CookidooSource(client, store)`, `name="cookidoo"`,
  `prefetched` → None.
- URL przepisu: `https://cookidoo.pl/recipes/recipe/pl/<id>` = `url` i `source_id`. Tylko id `^r\d+$`
  (własne przepisy usera pomijane).
- `list_urls(fetch=…)` (parametr nieużywany): najpierw id z kolekcji własnych, potem na przemian zarządzane i
  wyszukiwanie; bez duplikatów, kolejność deterministyczna.
  Wyszukiwanie: kategorie `VrkNavCategory-RPF-` 019, 002, 004, 005, 006, 001, 020, wyniki przeplatane po kategoriach.
  Kursor strony w `meta.cookidoo_search_page`: czytaj od kursora; gdy wszystkie id z poziomu są już znane
  (`recipe_source_ids` albo `crawl_skip`), przejdź na następny i zapisz kursor; maks. 3 poziomy na przebieg;
  pusty cały poziom → kursor 0 i stop. Kursor nie może przeskoczyć nieznanych id.
- `fetch(url) -> str`: JSON z `client.details`. `parse(url, text) -> Recipe | None` (None bez składników):
  `source="cookidoo"`, `title=name`, `image`, `servings=serving_size or None`, kcal/makro wg faktów wyżej,
  `minutes=total_time//60 or None`, `tags=("thermomix", *kategorie)`,
  `category_hint`: „Śniadanie”→"śniadanie"; „Zupy” i „Dania główne…”→"obiad"; „Przekąski”→"przekąska";
  „Desery i słodycze”, „Wypieki - słodkie”→"deser"; inne→None.
- Składnik: nazwa = część przed pierwszym przecinkiem; ilość/jednostka z `description` przez `split_amount_unit`
  (zakres „100 - 120 g” → 100 g); `text` = „<description> <pełna nazwa>” (bez wiodącej spacji).

### 6. Potok i crawl
- `pipeline.py`: `SOURCE_LABELS["cookidoo"]="Cookidoo"`. Cookidoo nie pasuje do bezargumentowych `SOURCE_FACTORIES`:
  `run_catalog` dostaje opcjonalny parametr fabryki klienta (seam testowy; None = Cookidoo pomijane),
  `default_crawl_runner` podaje prawdziwą, gdy `settings.cookidoo_configured`, i czyści blokadę logowania raz przy
  starcie (zmiana opcji restartuje add-on). Cookidoo bez loginu: pomijane bez wpisów błędu. Crawl Cookidoo używa
  `source.fetch` i limitu `settings.cookidoo_daily_limit`; klient zamykany po przebiegu. Wyjątek przy tym źródle
  nie przerywa pozostałych kroków potoku. Popraw `test_known_sources_have_factory_and_label`.
- `catalog.py` `crawl`: `CookidooAbort` (zdefiniuj w `sources/base.py` albo `fetcher.py` ogólny `SourceAbort`,
  żeby `catalog.py` nie znał Cookidoo) przy pobieraniu → zwróć zapytanie do dziennego licznika, zapisz
  `last_crawl_error`, przerwij pętlę. Abort z `list_urls` obsługuje już istniejąca gałąź.

### 7. Katalog (web)
- `web/catalog.py` + `katalog.html`: źródło `cookidoo` na liście źródeł tylko gdy włączone i skonfigurowane.
  Gdy dodatkowo konto ma `status='auth_error'` (dla bieżącego e-maila): baner `dz-err` `role="alert"`:
  „Cookidoo: logowanie nieudane — sprawdź e-mail i hasło w opcjach add-onu.”

### Testy (bez sieci)
Fałszywe `api_factory`/klient. Seamy: `CookidooClient` (token zapisany i użyty; rotacja; zmiana e-maila; zły login →
blokada doby bez ponowień; nowy dzień ponawia; 3 błędy z rzędu → abort; sentinel hasła/tokenu nie występuje w
`repr`, komunikatach, `meta` ani `caplog`), `CookidooSource` (kolejność URL-i, kursor, trzy warianty kcal, zakres
ilości), `run_catalog` (limit 40/własny, brak loginu = cisza, abort zwraca licznik), web (baner, ukrycie źródła),
config (zgodność opcji — istniejące testy).

DONE: komenda testu zielona w całości; raport z liczbą testów z pytest i listą zmienionych plików.

NIE RÓB: commit/push; bump wersji; planer, `plan_service`, `shopping` (C2/C3); prawdziwe połączenia z Cookidoo;
`secret-run`, `~/.secrets`; dane z próbki C0 w repo; refaktor innych źródeł.
