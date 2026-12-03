# Dieta 0.12.0 — gradacja słupków Garmina, cel kroków, kcal względem mediany 28 dni

## Context
Wykresy aktywności (`/profil`, 0.11.x) mają słupki w dwóch kolorach (pełny/niepełny) i nic nie mówią o tym, czy dzień był
dobry. Chcemy: kroki ocenione względem celu z Garmina, spalone kcal względem kroczącej mediany 28 dni, a cel kroków
widoczny też w /dzis i tabeli 14 dni. Fakt z próbki (`~/dev/garmin-spike/fixture.json`): `movement.steps.goal` jest
w każdym dniu i zmienia się codziennie (auto-cel), stąd **linia historii celu** na wykresie —
user sam to zaproponował, wybrał cel dnia z Garmina (świadomie, że auto-cel spada przy słabszym tygodniu).

Decyzje z wywiadu (2026-12-03):
- Kroki: 3 progi wzgl. celu dnia: <50% / 50–99% / ≥100%. Cel jako **schodkowa linia przez wszystkie dni** (zamiast
  osobnych kresek) — widać, jak cel zmieniał się w historii. Dymek: „kroki 4210 / cel 4610 (91%)”.
- kcal: krocząca mediana spalonych kcal z 28 poprzednich **pełnych** dni (min. 14 dni, inaczej słupek neutralny),
  progi <90% / 90–110% / >110%, schodkowa linia mediany; dymek „2450 kcal (+8% vs mediana)”.
- Cel kroków także w /dzis („kroki: 4210 / 4610”) i w tabeli 14 dni (kolumna „Cel”).
- Dzień niepełny zachowuje dotychczasowy styl `wc-bar-partial` (bez oceny), linie celu/mediany go obejmują.

Kto korzysta: osoby 1 i 2 w /profil i /dzis. Automatycznie: sync co godzinę zapisuje cel; jednorazowy backfill 120 dni.
Za zgodą: nic poza planem (wydanie objęte zgodą). Sukces: na żywo słupki w 3 odcieniach, linia celu i mediany,
cel w /dzis i tabeli, render 390 px bez poziomego przewijania.

Repo: `/config/addons/ha-dieta-app` (gałąź `main`), kod `dieta/app/src/dieta`, testy `dieta/app/tests`
(pytest z `--basetemp=/dev/shm/...`, notatka `reference_dieta_pytest_ramdisk`). Pierwszy krok implementacji:
kopia tego planu do `docs/ROADMAP_0.12.0.md`.

## E0 — sonda celu (bez kodu add-onu)
`~/dev/garmin-spike/goal_probe.py` (wzór `days.py`): token z `GARMIN_API_KEY`, dailysummaries 364 dni, wypisuje
tylko liczby: dni z `movement.steps.goal` / bez, min/max/mediana celu, pierwsza data z celem, cel dla dni bez
wellness, cel dla dzisiaj (niepełny dzień). Uruchomienie: `secret-run garmin -- ~/dev/garmin-spike/.venv/bin/python -I goal_probe.py`
(skrypt nie drukuje tokenu, URL ani nagłówków; błąd → tylko nazwa typu).
- Bramka: cel obecny w ≥90% dni z wellness → plan bez zmian. Inaczej staję i pytam (np. przenoszenie ostatniego celu).

## E1 — dane (Wykonawca: sonnet-worker, „ryzyko”: migracja)
- `garmin.py`: `GarminDay.steps_goal` z `movement.steps.goal` (`_num`).
- `store.py`: migracja v17 `ALTER TABLE activity_day ADD COLUMN steps_goal INTEGER;`, `BACKUP_BEFORE_VERSIONS` += 17;
  `ActivityDay.steps_goal: int | None = None` na końcu pól (`_ACTIVITY_COLUMNS` liczone z `fields`).
- `garmin_service.py`: mapowanie `steps_goal`; jednorazowy backfill: gdy brak meta `garmin_backfill_v17:<pid>`,
  sync pobiera `BACKFILL_DAYS = 120` zamiast `WINDOW_DAYS = 30`, po udanym zapisie ustawia meta.
- `realization.py`: `steps_goal` w `PersonDayLog` (obok `steps`, linia ~99/394).
- Testy: `test_garmin.py` (parsowanie, brak celu → None), `test_garmin_store.py` (migracja v17, round-trip,
  kopia `.pre-v17`), `test_garmin_service.py` (backfill raz, potem 30 dni; błąd → meta nieustawione).
- DONE: pytest zielony, ruff + mypy czyste. NIE RÓB: zmian UI, edycji istniejących migracji, wypisywania sekretów.

## E2 — UI (Wykonawca: haiku-worker)
- `web/chart.py`: `_bar_chart` dostaje klasę słupka i dymek z zewnątrz + opcjonalną serię linii odniesienia
  (`list[tuple[date, int]]`, schodkowa ścieżka `wc-ref`). Czyste funkcje: `steps_level(steps, goal)`,
  `rolling_median(rows, window=28, min_days=14)` (tylko pełne dni z `burned_kcal`, okno [d-28, d-1]),
  `kcal_level(v, median)`. Klasy `wc-l1/wc-l2/wc-l3` (niski/średni/wysoki); podpisy z legendą progów.
- `web/app.py`: zapytanie `activity_days` od `today - (ACTIVITY_DAYS - 1 + 28)`; do wykresu 90 dni, do mediany całość.
- `web/static/app.css`: 3 odcienie `--accent` (pełny / ~55% / ~25%), `wc-ref` cienka linia `--ink` przerywana;
  hover zachowany. Kontrast sprawdzony w jasnym i ciemnym motywie.
- `_activity.html`: kolumna „Cel”; `dzis.html`: „kroki: X / Y” gdy jest cel.
- Testy: `test_web_activity.py` (progi na granicach 50/100% i 90/110%, mediana przy <14 dniach → neutralny,
  linia celu, dzień niepełny bez oceny, kolumna Cel), test /dzis.
- DONE: pytest/ruff/mypy, zrzut 390 i 1280 px z danymi testowymi bez poziomego przewijania.
  NIE RÓB: zmian w `garmin*.py`, `store.py`, migracjach.

## Wydanie 0.12.0
`simplify` → `code-review` (+ silent-failure-hunter, pr-test-analyzer, security general-purpose na `<0.11.1>..HEAD`)
→ `release` (bump `config.yaml` + `pyproject.toml` + CHANGELOG, wydanie opublikowane) → aktualizacja przez Supervisor
→ weryfikacja na żywo (Playwright-HA przez ingress): baza v17 + `dieta.db.pre-v17`, backfill 120 dni po pierwszym
syncu (do 1 h lub „Odśwież”), wykresy, /dzis, tabela → zamknięcie ROADMAP, notatka pamięci.

## Rollback
Kolumna dodana addytywnie: powrót do 0.11.1 działa na bazie v17 (stary kod nie migruje wstecz i czyta nazwane kolumny).
Pełne cofnięcie danych: `dieta.db.pre-v17`. Kod: `git revert` commitów etapów.

## Weryfikacja
Etapy: pytest (RAM-dysk), ruff, mypy, verifier po workerze. Na żywo: jak w sekcji wydania.

## Postęp
- E0 ✅ 2026-12-03: `goal_probe.py` (364 dni): cel obecny w ≥90% dni z zegarkiem (bramka spełniona).
- E1 ✅ 2026-12-03: `a5c4b90`. Cel kroków w bazie (migracja v17, kopia `.pre-v17`), backfill 120 dni
  (meta `garmin_backfill_v17:<pid>`), `PersonDayLog.steps_goal`. verifier APPROVE; 1593 testy, ruff i mypy czyste.
  Pytest: `cd dieta/app && uv run --extra dev pytest -q --basetemp=/dev/shm/<unikalny> -o tmp_path_retention_policy=failed`
  (`/dev/shm` ma 64 MB; bez tej opcji pełny bieg kończy się „disk is full”).
- Drobne (świadomie): meta backfillu zostaje po rozłączeniu konta; pusta udana odpowiedź też go zamyka.
- E2 ✅ 2026-12-03: UI (odcienie `wc-l1..3`, linie `wc-ref`, kolumna „Cel”, cel w /dzis). verifier APPROVE,
  1609 testów, ruff i mypy czyste, render 390/1280 px bez poziomego przewijania. Dzień niepełny w dymku: sama wartość.
- Następny: **wydanie 0.12.0** (baza porównawcza `46a7d8e`).
- Recenzje przed wydaniem (simplify, code-review, silent-failure, testy, security): bez blokujących; poprawki `95d07e1`, `7ff3768`. Z historii niewypchniętych commitów usunięto liczby z sondy (lokalna kopia: gałąź `backup/pre-redact-0120`, nie wypychać). Świadomie zostają: backfill bez zapasowego okna 30 dni i bez resetu po ponownym połączeniu.

## Wydanie ✅ 2026-12-03 — v0.12.0
- 1611 testów, ruff i mypy czyste, `pubguard` bez uwag; wydanie opublikowane, zainstalowane przez Supervisor.
- Na żywo (ingress): `app.css?v=0.12.0`; po „Synchronizuj teraz” backfill zadziałał (wykresy 90 dni w 3 odcieniach,
  linie celu i mediany, 14/14 komórek „Cel”), „Dziś” pokazuje „kroki: X / Y”, 390 px bez poziomego przewijania,
  konsola bez błędów. Zrzut `/config/playwright/dieta-0120-profile-390.png`.
- Niesprawdzone bezpośrednio: obecność `dieta.db.pre-v17` na hoście (kopię i migrację pokrywają testy).
