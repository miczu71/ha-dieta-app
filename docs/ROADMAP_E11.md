# E11 — Cookidoo w Diecie (przepisy → planer → kalendarz i lista)

## Kontekst
Dieta 0.7.0 nie ma otwartego etapu. User chce, żeby plan częściej zawierał dania na Thermomix. Ustalenia z wywiadu (2026-12-02):
- potrzebna aktywna subskrypcja Cookidoo;
- do katalogu trafiają przepisy z nocnego wyszukiwania PL (z limitem) oraz wszystkie z kolekcji i ulubionych usera;
- planer ma tygodniowe minimum posiłków z Cookidoo (opcja), o ile pasują kcal i znajomość składników;
- przy „Zatwierdź” przepisy z Cookidoo idą do kalendarza „Mój tydzień”, a brakujące składniki jako dodatkowe pozycje na listę Cookidoo; „Cofnij” i ponowne zatwierdzenie aktualizują Cookidoo;
- login przez opcje add-onu: e-mail i hasło (`password`), token zapisany w `/data`.

**Kto korzysta:** obie osoby (Plan, Lista, Thermomix). **Automatycznie:** nocny import przepisów. **Za zgodą:** zapis do Cookidoo tylko przy „Zatwierdź”/„Cofnij”; ruszamy wyłącznie pozycje dodane przez Dietę. **Sukces:**
- ≥80% importowanych przepisów ma kcal ze źródła;
- plan tygodnia zawiera ≥ minimum posiłków z Cookidoo;
- po zatwierdzeniu dania są w kalendarzu na Thermomiksie, a brakujące pozycje na liście w aplikacji.

Repo: `/config/addons/ha-dieta-app`, `main`. Kod w `dieta/app/src/dieta`. Testy w `dieta/app`: `ruff check . && ruff format --check . && mypy && timeout 580 uv run --extra dev pytest -q`.

Ryzyko: API Cookidoo jest nieoficjalne (`cookidoo-api`, aiohttp), więc może się zmienić i grozi blokadą konta przy dużym ruchu. Dlatego niski limit nocny, odstępy między zapytaniami, błędy jako baner, a nie wyjątek.

## Etapy

**C0 — sonda na żywo (bez kodu add-onu, bramka).**
- User wpisuje `COOKIDOO_EMAIL`/`COOKIDOO_PASSWORD` do `~/.secrets/cookidoo.env` i dopisuje nazwę do `~/.claude/secrets-index.md`.
- Rozszerzam `~/dev/dieta-spike/scripts/e0_cookidoo.py` (tylko odczyt, wypisuje liczby i nazwy pól): subskrypcja, `search_recipes` PL (kategorie), kolekcje (managed/custom), `get_recipe_details` ×20 (kcal/makro na porcję, porcje, składniki), odczyt kalendarza i listy, odświeżenie tokenu.
- Uruchamia user: `! secret-run cookidoo -- <venv>/bin/python …`. Sprawdzam też, czy 0.19 instaluje się na musl (pip wybrał 0.18.4 przy `--only-binary`).
- Bramka: wyszukiwanie PL działa i ≥80% próbki ma kcal. Niezaliczona → stop i pytanie.

**C1 — klient, konto, źródło w katalogu (ryzyko → sonnet-worker).**
- `requirements.txt` + `pyproject`: `cookidoo-api` (wersja z C0).
- Nowy `dieta/cookidoo.py`: synchroniczna fasada (`asyncio.run` w wątku), ładowanie i zapis tokenu, odświeżanie, brak sekretów w `repr` i wyjątkach (wzór `zepp.py`).
- Migracja 14 (kopia `pre-v14`):
  - `cookidoo_account` (token_json, status, last_error);
  - `cookidoo_push` (week_start, kind ∈ {calendar, item}, cookidoo_id, recipe_id, date), żeby ruszać tylko swoje pozycje.
- `sources/cookidoo.py` implementuje `RecipeSource`:
  - `list_urls`: kolekcje oraz wyszukiwanie po kategoriach do limitu `cookidoo_daily_limit` (domyślnie 40);
  - `prefetched`: szczegóły przepisu → `Recipe` (kcal ze źródła, `kcal_source='source'`, tag `thermomix`, URL cookidoo.pl).
- Rejestr: `pipeline.py` `SOURCE_FACTORIES`/`SOURCE_LABELS`, `settings.py` `KNOWN_SOURCES`.
- `config.yaml`: `cookidoo` w `sources`, `cookidoo_email`, `cookidoo_password: password?`, `cookidoo_daily_limit`. Do tego `translations/pl|en.yaml`.
- Baner błędu logowania w Katalogu. Składniki przez istniejące `map_recipe_ingredients`.
- Testy bez sieci (wstrzyknięty fałszywy klient).

**C2 — minimum Cookidoo w planerze.**
- Opcja `cookidoo_min_per_week` (domyślnie 3, 0 = wyłączone).
- `planner.generate` dobiera najpierw najlepsze przepisy z Cookidoo spełniające kcal i znajomość, do minimum. Gdy za mało kandydatów → ostrzeżenie w `Outcome` (jak próg śniadań).
- `swap_session`/`swap_day` nie schodzą poniżej minimum, gdy jest zamiennik z Cookidoo.
- Testy planera z fałszywym katalogiem.

**C3 — zapis do Cookidoo przy Zatwierdź/Cofnij.**
- Zaczep w `plan_service.approve`/`undo` (`plan_service.py:387,466`), w tle przez `to_thread`, bez blokowania odpowiedzi:
  - przy zatwierdzeniu przepisy z Cookidoo idą do kalendarza na dzień gotowania;
  - brakujące składniki z `shopping.shopping_list` (`shopping.py:323`) idą jako dodatkowe pozycje;
  - id zapisuję w `cookidoo_push`;
  - przy ponownym zatwierdzeniu i przy „Cofnij” najpierw usuwam pozycje z `cookidoo_push` dla tego tygodnia.
- Błąd → `last_error` + baner w Planie („nie zapisano do Cookidoo”) i przycisk „Wyślij ponownie”.
- Testy z fałszywym klientem (idempotencja, cofnięcie, cudze pozycje nietknięte).

**Wydanie 0.8.0:** `simplify` → `code-review` (+ silent-failure-hunter, pr-test-analyzer, security na `v0.7.0..HEAD`) → `release` → na żywo:
- migracja v14 i kopia;
- nocny import przepisów Cookidoo (albo ręczne „Odśwież”) z kcal;
- wygenerowany plan z minimum;
- zatwierdzenie → wpis w kalendarzu i na liście w aplikacji Cookidoo (sprawdza user na telefonie/TM);
- „Cofnij” usuwa te pozycje.

Każdy etap C1–C3 ma w `docs/PLAN_E11_C<n>.md` sekcję **Wykonawca** (pliki, testy, DONE, NIE RÓB). Wykonanie: worker → claimcheck → verifier. Jedno wydanie na koniec.

## Rollback
- Szybki: usunąć `cookidoo` z `sources` i ustawić `cookidoo_min_per_week: 0`; Dieta działa jak w 0.7.0.
- Pełny: reinstalacja 0.7.0 i przywrócenie `dieta.db.pre-v14`, bo migracja 14 tylko dodaje tabele.
- Pozycje w Cookidoo: „Cofnij” planu albo ręcznie w aplikacji (Dieta dodaje tylko swoje, oznaczone w `cookidoo_push`).

## Pierwszy krok po zatwierdzeniu
Kopia planu → `docs/ROADMAP_E11.md` w repo i commit docs. Potem C0: instrukcja dla usera (plik sekretów) i rozszerzona sonda.

## Weryfikacja
Na każdym etapie: ruff, mypy i pytest w `dieta/app`, verifier ACCEPT. Na żywo po wydaniu: punkty z sekcji „Wydanie” oraz logi add-onu bez wyjątków przez SSH `docker logs`.

## Stan
**E11 ZAMKNIĘTA 2026-12-02.** 0.8.0 na żywo, próba na koncie Cookidoo zaliczona:
- crawl: 40 przepisów Cookidoo, wszystkie z kcal ze źródła;
- plan tygodnia 2026-11-30: 3 posiłki z Cookidoo (jedna sesja obiadowa, minimum 3);
- „Zatwierdź”: 1 wpis w kalendarzu (2.12) i 32 pozycje na liście; user potwierdził w aplikacji;
- „Cofnij”: pozycje i wpis usunięte (API: kalendarz pusty, na liście żadnej pozycji w formacie Diety); aplikacja
  pokazywała wpis w kalendarzu do ponownego odświeżenia (stary widok, nie błąd Diety).

Otwarte drobne (bez planu):
- „Cofnij” przy świeżo zatwierdzonym planie usuwa tylko wpisy z Cookidoo, plan zostaje „Zatwierdzony” — nazwa myli;
- planer może wybrać przepis dla dzieci (BLW) i skalować go do ok. 1,8 porcji na dorosłego.

### Historia
**0.8.0 WYDANE i zainstalowane 2026-12-02** (CI zielone; na żywo: migracja v14, kopia `pre-v14`, v0.8.0 w UI,
Plan/Lista/Katalog 200, konsola bez błędów).

**Przegląd przed wydaniem ZROBIONY 2026-12-02** (code-review, silent-failure-hunter, testy, security): poprawione
m.in. błąd 503/429 traktowany jak złe hasło, duplikaty i sieroty po utraconej odpowiedzi, wpisy innego konta,
dzień gotowania po wymianie pierwszego dnia, „Cofnij” w szkicu. 1113 testów, ruff/mypy czyste. Następne: wydanie 0.8.0.
Świadomie zostawione: ponowna wysyłka dodaje pozycje od nowa (znikają odhaczenia), `list_urls` poza limitem
dziennym, nocny crawl i zapis planu bez wspólnej blokady.

**C3 ZROBIONE 2026-12-02** (`c244c95`, plan `docs/PLAN_E11_C3.md`): `cookidoo_push.py`, banery w Planie, „Wyślij
ponownie”. Verifier APPROVE. `simplify` zrobione (fabryka klienta,
`is_past_week`, `has_removable`; 1093 testy). **Następne: code-review → wydanie 0.8.0** (baza `4e23016..HEAD`,
tagu `v0.7.0` nie ma lokalnie).
Odłożone z simplify (do oceny w code-review): `_search` liczy wygasłe `crawl_skip` jako znane (bez TTL
`catalog._skip_active`); `list_urls` pyta Cookidoo także przy wyczerpanym limicie; sync usuwa i dodaje wszystko
od nowa; pętla zamiennika w planerze zdublowana z `_apply_discovery`.
Znane, nieblokujące: utracona odpowiedź po udanym dodaniu → duplikat pozycji / osierocony wpis; ten sam przepis
dodany przez usera po naszym zapisie znika z naszym; nocny crawl i zapis planu bez wspólnej blokady.
Do sprawdzenia na żywo: format `calendar_week` (id dnia = data ISO, id przepisów) i odpowiedź `add_additional_items`.

**C2 ZROBIONE 2026-12-02** (`e3223b6`, plan `docs/PLAN_E11_C2.md`): `cookidoo_min_per_week` (3, 0 = wył.; liczone
posiłki dzień × slot; działa tylko przy źródle `cookidoo` i loginie). ruff/mypy czyste, 1065 testów jednym
przebiegiem, verifier APPROVE. Niewydane i niezapushowane. Następny: **C3** (`docs/PLAN_E11_C3.md` do napisania).
Do sprawdzenia na żywo przy wydaniu: czy `storage_days` przepisów Cookidoo wystarcza na długość sesji (kandydat
krótszy niż blok nie jest dobierany → ostrzeżenie o brakującym minimum).

C0 zaliczone, **C1 ZROBIONE 2026-12-02** (`5946ac2` + poprawka jednostek kcal), niewydane i niezapushowane.
Wydanie 0.8.0 dopiero po C3 (bez bumpu wersji w etapach).

C1 — weryfikacja: 1048 testów jednym przebiegiem, ruff/mypy czyste, verifier REJECT (błąd `parse` nie liczony) →
poprawione; po poprawce jednostek tylko testy Cookidoo (69). Na żywo (odczyt, tymczasowa baza): `list_urls`
zwraca przepisy, druga sesja na zapisanym tokenie działa, kcal w próbce 40: 33 przed poprawką jednostek, 5 z 7 braków to
`1 + „kromkę/porcja/porcje”` (teraz liczone). Stronicowanie: `page` od 0, zawsze 20 pozycji, kategoria bez `query` działa.

Do przeglądu przed wydaniem (nieblokujące):
- przepis, na którym padł 3. błąd sieci (abort), dostaje licznik porażek;
- trwale zepsuta kategoria/strona kolekcji wstrzymuje kursor wyszukiwania;
- baner `auth_error` zostaje po restarcie do pierwszego udanego logowania;
- do ~43 zapytań listujących na przebieg poza dziennym limitem.

Przy wydaniu: istniejące instalacje mają własną listę `sources` → user dopisuje `cookidoo` i wpisuje login w opcjach.

## C0 — wynik: BRAMKA ZALICZONA (2026-12-02)
Sonda `~/dev/dieta-spike/scripts/c0_cookidoo.py` (0.18.4, tylko odczyt), próbka `~/dev/dieta-spike/data/c0_cookidoo.json` (24 przepisy).
- Lokalizacja: `get_localization_options(country="pl", language="pl")` (nie `pl-PL`). Status subskrypcji czytelny.
- Login hasłem, token w nowej sesji i `refresh()` działają. **`refresh()` zmienia refresh_token** → zapisywać po każdym
  odświeżeniu (`on_auth_data_update`). Złe hasło daje `CookidooAuthException` „redirected off the authentication host”
  → po błędzie logowania nie ponawiać w pętli (do następnej doby albo zmiany opcji).
- Wyszukiwanie (`languages="pl"`, wyniki w `.recipes`): 8 zapytań, 152 unikalne. Zwraca 20 mimo `page_size=10`,
  `total`=20; **stronicowanie (`page`) niesprawdzone** — sprawdzić w C1.
- Kolekcje zarządzane i własne czytelne.
- Szczegóły: kcal 24/24, porcje 24/24, składniki 24/24. `nutrition_groups[].recipe_nutritions[]`: `quantity`+`unit_notation`
  = 1 „porcję”/„sztukę”/„kawałek” (wartości na jednostkę, `serving_size` = liczba jednostek) albo 100 „g”
  (1/24; wtedy `kcal=None`, tylko `kcal_100g`). Typy: `kcal`, `protein`, `fat`, `carb2`.
- Składniki: `{id, name, description}`; `name` w dopełniaczu, czasem z dopiskiem po przecinku („…, bez skóry”),
  `description` = ilość („600 g”, „0.5 łyżeczki”, „100 - 120 g”, „1”, "").
- Kategorie PL, np. „Śniadanie”, „Zupy”, „Dania główne - …”, „Przystawki i sałatki”, „Przekąski”, „Desery i słodycze”.
- Konto może mieć własne dodatkowe pozycje listy — w C3 ruszać wyłącznie id z `cookidoo_push`.

## Uwagi do planu C1 (z czytania kodu)
- Kontrakt `RecipeSource` zakłada `fetch: str -> str` (HTTP). Cookidoo potrzebuje własnego klienta: źródło daje własne
  `fetch(url)` (JSON szczegółów), `pipeline.run_catalog` używa go zamiast wspólnego i bierze limit `cookidoo_daily_limit`.
- Kolejność URL-i: kolekcje własne, potem na przemian zarządzane i wyszukiwanie; odstęp ≥1 s między zapytaniami.
