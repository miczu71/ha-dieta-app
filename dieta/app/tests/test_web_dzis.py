import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from dieta import own_meals, shopping
from dieta.estimate import NutritionSeed, load_nutrition_seed
from dieta.nutrition_lookup import NutritionValue, fill_ingredient_nutrition
from dieta.settings import Settings
from dieta.sources.base import RawIngredient, Recipe
from dieta.store import (
    ActivityDay,
    GarminAccount,
    Profile,
    RecipeMeta,
    SnackEntry,
    SnackNotFound,
    Store,
    TemplateItem,
)
from dieta.web.app import create_app


def _table_filler(settings: Settings) -> own_meals.Filler:
    def fill(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
        found: dict[int, NutritionValue] = {}
        fill_ingredient_nutrition(items, seed, None, None, found.__setitem__)
        return found

    return fill


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wartości składników w testach tylko z tabeli: bez Open Food Facts i LLM."""
    monkeypatch.setattr(own_meals, "default_filler", _table_filler)


def _recipe(sid: str, title: str, kcal: float) -> Recipe:
    return Recipe(
        source="respo",
        source_id=sid,
        title=title,
        url=f"https://example.org/{sid}",
        image=None,
        servings=2,
        kcal=kcal,
        protein=25,
        carbs=40,
        fat=12,
        minutes=30,
        tags=(),
        category_hint=None,
        ingredients=(RawIngredient("1 ryż", 1, None, "ryż"),),
    )


def _client(tmp_path: Path) -> tuple[TestClient, Store]:
    s = Settings(data_dir=tmp_path, log_level="info", dev=True)
    store = Store(s.db_path)
    app = create_app(s, sync_runner=lambda: 0, crawl_runner=lambda src: {})
    return TestClient(app, follow_redirects=False), store


def _demo(store: Store, people: tuple[int, ...] = (1, 2)) -> None:
    for pid in people:
        store.save_profile(
            Profile(pid, "f", date(date.today().year - 30, 1, 1), 165.0, 2, "maintain", 0.0, None, None, 0.3)
        )
        store.add_weight(pid, date(2026, 11, 1), 70.0)
    for category, base in (("lunch", 380.0), ("dinner", 420.0), ("breakfast", 300.0)):
        for i in range(4):
            store.upsert_recipe(
                _recipe(f"{category}{i}", f"Danie {category} {i}", base + 10 * i),
                RecipeMeta(category, 3, True, "rule"),
            )


def _location(resp: httpx.Response) -> dict[str, list[str]]:
    return parse_qs(urlsplit(resp.headers["location"]).query)


def _week() -> date:
    today = date.today()
    return today - timedelta(days=today.weekday())


def _approve(client: TestClient) -> None:
    client.post("/plan/generuj", data={"tydzien": _week().isoformat()})
    client.post("/plan/zatwierdz", data={"tydzien": _week().isoformat()})


def _today_slot(store: Store) -> str:
    plan = store.plan(_week())
    assert plan is not None
    meals = [
        m for m in store.plan_meals(plan.id) if m.day == date.today().weekday() and m.p1_portions is not None
    ]
    assert meals
    return meals[0].slot


def _mark(client: TestClient, day: date, slot: str, stan: str, **extra: str) -> httpx.Response:
    data = {"dzien": day.isoformat(), "osoba": "1", "slot": slot, "stan": stan, **extra}
    return client.post("/dzis/odhacz", data=data)


def test_dzis_renders_meals_with_actions(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    page = client.get("/dzis")
    assert page.status_code == 200
    assert "dz-meal-log" in page.text
    assert "Danie" in page.text
    assert 'name="stan" value="zjedzone"' in page.text


def test_nav_has_dzis_and_bilans_tabs(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    text = client.get("/plan").text
    assert 'href="dzis"' in text
    assert 'href="bilans"' in text


def test_eaten_then_bilans_and_day_view(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    slot = _today_slot(store)
    resp = _mark(client, today, slot, "zjedzone")
    assert resp.status_code == 303
    assert _location(resp)["notice"] == ["ok"]
    entries = store.meal_log(today, today)
    assert len(entries) == 1
    assert entries[0].status == "eaten" and entries[0].kcal > 0
    page = client.get(f"/dzis?dzien={today.isoformat()}")
    assert "zjedzone · " in page.text
    bilans = client.get(f"/bilans?tydzien={_week().isoformat()}")
    assert bilans.status_code == 200
    assert f"{entries[0].kcal:.0f}" in bilans.text
    assert "odchylenie" in bilans.text
    assert "Bez odpowiedzi" in bilans.text


def test_skipped_state(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    slot = _today_slot(store)
    _mark(client, today, slot, "pominiete")
    entries = store.meal_log(today, today)
    assert [(e.status, e.kcal) for e in entries] == [("skipped", 0.0)]
    assert "pominięte" in client.get(f"/dzis?dzien={today.isoformat()}").text


def test_substitute_with_decimal_comma(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    slot = _today_slot(store)
    resp = _mark(client, today, slot, "zamiennik", nazwa="Kanapka", kcal="350,5", bialko="12")
    assert _location(resp)["notice"] == ["ok"]
    (entry,) = store.meal_log(today, today)
    assert entry.status == "substitute"
    assert entry.title == "Kanapka"
    assert entry.kcal == 350.5
    assert entry.protein == 12.0 and entry.fat is None
    assert "zamiennik: Kanapka" in client.get(f"/dzis?dzien={today.isoformat()}").text


def test_reset_removes_row(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    slot = _today_slot(store)
    _mark(client, today, slot, "zjedzone")
    resp = _mark(client, today, slot, "reset")
    assert _location(resp)["notice"] == ["ok"]
    assert store.meal_log(today, today) == []


def test_draft_plan_shows_no_actions_and_rejects_post(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": _week().isoformat()})
    page = client.get("/dzis")
    assert 'name="stan"' not in page.text
    assert "Zatwierdź" in page.text
    today = date.today()
    resp = _mark(client, today, _today_slot(store), "zjedzone")
    assert _location(resp)["notice"] == ["not_approved"]
    assert store.meal_log(today, today) == []


def test_out_of_window_is_read_only_and_rejected(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    old = today - timedelta(days=8)
    assert 'name="stan"' not in client.get(f"/dzis?dzien={old.isoformat()}").text
    assert 'name="stan"' not in client.get(f"/dzis?dzien={(today + timedelta(days=1)).isoformat()}").text
    resp = _mark(client, old, _today_slot(store), "zjedzone")
    assert _location(resp)["notice"] == ["out_of_window"]
    resp = _mark(client, today + timedelta(days=1), _today_slot(store), "zjedzone")
    assert _location(resp)["notice"] == ["out_of_window"]
    assert store.meal_log(old, today + timedelta(days=1)) == []


def test_bad_input_changes_nothing(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    slot = _today_slot(store)
    cases = [
        _mark(client, today, slot, "xxx"),
        _mark(client, today, slot, "zamiennik", nazwa="A", kcal="abc"),
        _mark(client, today, slot, "zamiennik", nazwa="A", kcal="-5"),
        _mark(client, today, slot, "zamiennik", nazwa="A", kcal="nan"),
        _mark(client, today, slot, "zamiennik", nazwa="   ", kcal="100"),
        _mark(client, today, slot, "zjedzone", bialko="x"),
        client.post("/dzis/odhacz", data={"dzien": "zla", "osoba": "1", "slot": slot, "stan": "zjedzone"}),
        client.post(
            "/dzis/odhacz", data={"dzien": today.isoformat(), "osoba": "3", "slot": slot, "stan": "zjedzone"}
        ),
        client.post(
            "/dzis/odhacz",
            data={"dzien": today.isoformat(), "osoba": "1", "slot": "brunch", "stan": "zjedzone"},
        ),
    ]
    for resp in cases:
        assert _location(resp)["notice"] == ["bad"]
    assert store.meal_log(today, today) == []


def test_substitute_name_is_escaped(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    today = date.today()
    _mark(client, today, _today_slot(store), "zamiennik", nazwa="<script>alert(1)</script>", kcal="100")
    text = client.get(f"/dzis?dzien={today.isoformat()}").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "<script>alert(1)" not in text


def test_bad_day_param_falls_back_to_today(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    page = client.get("/dzis?dzien=nie-data")
    assert page.status_code == 200
    assert "Uzupełnij profile" in page.text


def test_bilans_without_plan_renders(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    resp = client.get("/bilans?tydzien=2000-01-05")
    assert resp.status_code == 200
    assert "Brak planu na ten tydzień" in resp.text
    assert "Uzupełnij profile" in resp.text


def test_bilans_with_plan_renders_table(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approve(client)
    resp = client.get(f"/bilans?tydzien={_week().isoformat()}")
    assert resp.status_code == 200
    assert "dz-table" in resp.text
    assert "Zostało porcji" in resp.text
    assert 'name="stan"' not in resp.text


def test_out_of_range_dates_do_not_crash(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    assert client.get("/dzis?dzien=9999-12-31").status_code == 200
    assert client.get("/dzis?dzien=0001-01-01").status_code == 200
    assert client.get("/bilans?tydzien=9999-12-27").status_code == 200
    resp = client.post("/dzis/odhacz", data={"dzien": date.today().isoformat(), "osoba": "9" * 5000})
    assert resp.status_code == 303


def _activity(day: date, total: int, *, complete: bool = True, until: str | None = None) -> ActivityDay:
    return ActivityDay(day, total, None, None, 0, None, True, until, complete, 0)


def _link(store: Store, status: str = "linked") -> None:
    store.save_garmin_account(
        GarminAccount(1, "SYNTH-KEY", None, None, status, None, None)  # type: ignore[arg-type]
    )


def _bilans_rows(html: str) -> dict[str, list[str]]:
    """Wiersze tabeli bilansu: nagłówek wiersza -> teksty komórek (bez zbędnych odstępów)."""
    rows: dict[str, list[str]] = {}
    for chunk in html.split("<tr")[1:]:
        cells = [
            " ".join(re.sub(r"<[^>]+>", " ", c).split())
            for c in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", chunk, re.S)
        ]
        rows[cells[0]] = cells[1:]
    return rows


def test_without_garmin_account_nothing_about_burned(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    store.upsert_activity_days(1, [_activity(date.today(), 2400, complete=False)])
    for url in ("/dzis", "/bilans"):
        text = client.get(url).text
        assert "Spalone" not in text and "spalone" not in text


def test_dzis_garmin_account_without_data_shows_dash(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store)
    text = client.get("/dzis").text
    assert text.count("Spalone wg Garmina") == 1  # tylko osoba z kontem
    assert "Spalone wg Garmina: —" in text
    assert "zjedzone − spalone" not in text


@pytest.mark.parametrize(
    ("suffix", "shown"),
    [("T23:00:00", " (do 23:00)"), (" 23:00 +01", " (do 23:00)"), ("?", "")],
)
def test_dzis_garmin_partial_today(tmp_path: Path, suffix: str, shown: str) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store, "reconnect")
    today = date.today()
    store.upsert_activity_days(1, [_activity(today, 1100, complete=False, until=today.isoformat() + suffix)])
    store.save_entries([], [(SnackEntry(None, today, 1, "Baton", 222.0, None, None, None), [])])
    text = " ".join(client.get("/dzis").text.split())
    assert f"Spalone wg Garmina: 1100 kcal{shown} · zjedzone − spalone: -878 kcal · kroki: 0</p>" in text
    assert "aktywność" not in text


def test_bilans_garmin_column(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store)
    week = _week() - timedelta(days=7)  # miniony tydzień: wszystkie dni zamknięte
    store.save_entries([], [(SnackEntry(None, week, 1, "Baton", 222.0, None, None, None), [])])
    store.save_entries(
        [], [(SnackEntry(None, week + timedelta(days=1), 1, "Baton", 500.0, None, None, None), [])]
    )
    store.upsert_activity_days(
        1, [_activity(week, 2400), _activity(week + timedelta(days=1), 1500, complete=False)]
    )
    html = client.get(f"/bilans?tydzien={week.isoformat()}").text
    assert html.count(": spalone</th>") == 1
    assert "spalone wg Garmina" in html
    rows = _bilans_rows(html)
    monday_row, tuesday_row = list(rows)[1], list(rows)[2]
    assert len(rows[monday_row]) == 3
    assert rows[monday_row][1] == "2400 różnica -2178"
    assert rows[tuesday_row][1] == "—"
    assert rows["Tydzień"][1] == "2400 różnica -2178 z 1 dnia"
    assert rows["Bez odpowiedzi"][1] == "" and rows["Zostało porcji"][1] == ""


def test_bilans_garmin_today_and_future_are_dash(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store)
    store.upsert_activity_days(1, [_activity(date.today(), 900)])
    rows = _bilans_rows(client.get(f"/bilans?tydzien={_week().isoformat()}").text)
    days = list(rows)[1:8]
    assert [rows[d][1] for d in days] == ["—"] * 7
    assert rows["Tydzień"][1] == "—"


class _Form(HTMLParser):
    """Pola formularza wpisu tak, jak wysłałaby je przeglądarka bez JavaScriptu."""

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self._inside = False
        self._select = ""
        self._textarea = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self._inside = a.get("action") in ("wpis", "../wpis")
        if not self._inside:
            return
        if tag == "input" and "name" in a:
            if a.get("type") != "checkbox" or "checked" in a:
                self.data[a["name"]] = a.get("value", "")
        elif tag == "textarea":
            self._textarea = a["name"]
            self.data[self._textarea] = ""
        elif tag == "select":
            self._select = a["name"]
        elif tag == "option" and self._select and "selected" in a:
            self.data[self._select] = a["value"]

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False
        if tag == "select":
            self._select = ""
        if tag == "textarea":
            self._textarea = ""

    def handle_data(self, data: str) -> None:
        if self._textarea:
            self.data[self._textarea] += data


def _fields(page: httpx.Response) -> dict[str, str]:
    assert page.status_code == 200
    parser = _Form()
    parser.feed(page.text)
    return parser.data


def _open(client: TestClient, slot: str, person: int = 1, day: date | None = None) -> dict[str, str]:
    day = day or date.today()
    return _fields(client.get(f"/wpis?dzien={day.isoformat()}&osoba={person}&slot={slot}"))


def _rows(data: dict[str, str], *rows: tuple[str, str, str]) -> dict[str, str]:
    for i, (name, amount, unit) in enumerate(rows):
        data |= {f"nazwa{i}": name, f"ilosc{i}": amount, f"jm{i}": unit}
    return data


def _submit(client: TestClient, data: dict[str, str], action: str) -> httpx.Response:
    return client.post("/wpis", data={**data, "akcja": action})


def _check_and_save(client: TestClient, data: dict[str, str], **extra: str) -> httpx.Response:
    checked = _fields(_submit(client, data, "sprawdz"))
    return _submit(client, checked | extra, "zapisz")


EGGS = (("jajko", "3", "szt"), ("masło", "10", "g"))


def _expected_eggs() -> tuple[float, float]:
    seed = load_nutrition_seed()
    egg, butter = seed.find("jajko"), seed.find("masło")
    assert egg is not None and butter is not None and egg[1].piece_g is not None
    grams = 3 * egg[1].piece_g
    return (
        egg[1].kcal * grams / 100 + butter[1].kcal / 10,
        egg[1].protein * grams / 100 + butter[1].protein / 10,
    )


def _own_client(tmp_path: Path) -> tuple[TestClient, Store]:
    client, store = _client(tmp_path)
    _demo(store)
    store.set_own_slots(1, ["breakfast"])
    return client, store


def test_scrambled_eggs_end_to_end(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    page = client.get("/dzis")
    assert "własny posiłek" in page.text and ">Wpisz</a>" in page.text
    assert "Brak posiłków" not in page.text

    resp = _check_and_save(client, _rows(_open(client, "breakfast"), *EGGS))
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("dzis?")
    assert _location(resp)["notice"] == ["ok"]

    kcal, protein = _expected_eggs()
    (row,) = store.meal_log(today, today)
    assert (row.status, row.recipe_id, row.portions, row.title) == ("substitute", None, None, "jajka, masło")
    assert row.kcal == pytest.approx(kcal)
    assert row.protein == pytest.approx(protein)
    assert {r.source for r in store.ingredient_nutrition().values()} == {"table"}
    assert {r.status for r in store.ingredient_nutrition().values()} == {"auto"}
    page = client.get("/dzis")
    assert f"jajka, masło · {kcal:.0f} kcal" in page.text
    assert f"{kcal:.0f} / " in page.text and ">Edytuj</a>" in page.text
    assert f"{kcal:.0f}" in client.get(f"/bilans?tydzien={_week().isoformat()}").text


def test_check_writes_nothing(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    page = _submit(client, _rows(_open(client, "breakfast"), *EGGS), "sprawdz")
    assert "z tabeli" in page.text and "Razem:" in page.text
    assert _fields(page)["dla0"] == "jajka"
    assert store.meal_log(date.today(), date.today()) == []
    assert store.ingredient_nutrition() == {}
    assert not {"jajka", "masło"} & set(store.ingredient_names().values())


def test_first_save_only_previews_automatic_values(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    page = _submit(client, _rows(_open(client, "breakfast"), *EGGS), "zapisz")
    assert page.status_code == 200 and "Nic nie zapisano" in page.text
    assert store.meal_log(date.today(), date.today()) == []
    assert _submit(client, _fields(page), "zapisz").status_code == 303


def test_unknown_ingredient_blocks_save_until_values_given(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    data = _rows(_open(client, "breakfast"), ("Xyzzy specjalne", "2", "szt"))
    page = _submit(client, data, "zapisz")
    assert "brak danych" in page.text
    again = _submit(client, _fields(page), "zapisz")
    assert again.status_code == 200
    assert store.meal_log(date.today(), date.today()) == []

    filled = _fields(again) | {"kcal0": "200", "b0": "10,5", "t0": "5", "w0": "20"}
    without_piece = _submit(client, filled, "zapisz")
    assert without_piece.status_code == 200 and "podaj wagę sztuki" in without_piece.text
    resp = _submit(client, _fields(without_piece) | {"szt0": "50"}, "zapisz")
    assert resp.status_code == 303
    (row,) = store.meal_log(date.today(), date.today())
    assert (row.kcal, row.protein) == (pytest.approx(200.0), pytest.approx(10.5))
    (value,) = store.ingredient_nutrition().values()
    assert (value.name, value.source, value.status, value.confidence, value.piece_g) == (
        "xyzzy specjalne",
        "manual",
        "approved",
        "high",
        50.0,
    )


def test_corrected_value_is_saved_as_manual(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    resp = _check_and_save(client, _rows(_open(client, "breakfast"), ("masło", "100", "g")), kcal0="700")
    assert resp.status_code == 303
    (value,) = store.ingredient_nutrition().values()
    assert (value.kcal, value.source, value.status) == (700.0, "manual", "approved")
    assert store.meal_log(date.today(), date.today())[0].kcal == pytest.approx(700.0)


@pytest.mark.parametrize(
    "change",
    [
        {"ilosc0": "0"},
        {"ilosc0": "5001"},
        {"jm0": "ml"},
        {"nazwa0": "x" * 81},
        {"kcal0": "901"},
        {"b0": "abc"},
        {"ilosc0": "5000"},  # masło 5000 g: ponad limit kcal wpisu
        {"tez": "1", "mnoznik": "6"},
        {"tez": "1", "mnoznik": "x"},
    ],
)
def test_validation_error_keeps_input_and_writes_nothing(tmp_path: Path, change: dict[str, str]) -> None:
    client, store = _own_client(tmp_path)
    store.set_own_slots(2, ["breakfast"])
    checked = _fields(_submit(client, _rows(_open(client, "breakfast"), ("masło", "10", "g")), "sprawdz"))
    page = _submit(client, checked | change, "zapisz")
    assert page.status_code == 200 and 'role="alert"' in page.text
    for key, value in change.items():
        if key in ("ilosc0", "nazwa0"):
            assert _fields(page)[key] == value
    assert store.meal_log(date.today(), date.today()) == []
    assert store.ingredient_nutrition() == {}


def test_more_rows_and_row_limit(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    data = _rows(_open(client, "breakfast"), ("masło", "10", "g"))
    more = _fields(_submit(client, data, "wiecej"))
    assert more["nazwa0"] == "masło" and "nazwa5" in more
    too_many = _rows(data, *[("masło", "1", "g")] * 21)
    page = _submit(client, too_many, "zapisz")
    assert "Maksymalnie 20" in page.text
    assert store.meal_log(date.today(), date.today()) == []


def test_edit_prefills_and_overwrites_items(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _check_and_save(client, _rows(_open(client, "breakfast"), *EGGS))
    form = _open(client, "breakfast")
    assert (form["nazwa0"], form["ilosc0"], form["jm0"], form["nazwa1"]) == ("jajka", "3", "szt", "masło")
    resp = _submit(client, form | {"ilosc0": "2", "nazwa1": "", "ilosc1": ""}, "zapisz")
    assert resp.status_code == 303  # wartości już w bazie: bez ponownego podglądu
    assert [(i.name, i.amount) for i in store.meal_log_items(today, 1, "breakfast")] == [("jajka", 2.0)]
    assert len(store.meal_log(today, today)) == 1


def test_substitute_for_planned_meal_keeps_recipe_and_portions(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": _week().isoformat()})
    today = date.today()
    slot = _today_slot(store)
    draft = client.get(f"/wpis?dzien={today.isoformat()}&osoba=1&slot={slot}")
    assert draft.status_code == 303 and _location(draft)["notice"] == ["not_approved"]
    client.post("/plan/zatwierdz", data={"tydzien": _week().isoformat()})
    page = client.get("/dzis").text
    assert ">Zamiennik</a>" in page and "Ręcznie kcal" in page
    assert _check_and_save(client, _rows(_open(client, slot), *EGGS)).status_code == 303
    (row,) = store.meal_log(today, today)
    plan = store.plan(_week())
    assert plan is not None
    meal = next(m for m in store.plan_meals(plan.id) if m.day == today.weekday() and m.slot == slot)
    assert row.recipe_id is not None and row.portions == meal.p1_portions
    assert ">Edytuj</a>" in client.get("/dzis").text
    # ręczne kcal nadpisuje wpis i kasuje składniki
    _mark(client, today, slot, "zamiennik", nazwa="Kanapka", kcal="100")
    assert store.meal_log_items(today, 1, slot) == []


def test_also_for_other_person_with_multiplier(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    data = _rows(_open(client, "breakfast"), ("masło", "10", "g"))
    refused = _check_and_save(client, data, tez="1", mnoznik="1,5")
    assert refused.status_code == 200 and "Nic nie zapisano" in refused.text
    assert store.meal_log(today, today) == [] and store.ingredient_nutrition() == {}

    store.set_own_slots(2, ["breakfast"])
    assert _check_and_save(client, data, tez="1", mnoznik="1,5").status_code == 303
    first, second = store.meal_log(today, today)
    assert (first.kcal, second.kcal) == (pytest.approx(74.0), pytest.approx(111.0))
    assert store.meal_log_items(today, 2, "breakfast")[0].amount == 15.0


def test_editing_a_snack_cannot_copy_it_to_the_other_person(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    today = date.today()
    data = _rows(_open(client, "przekaska"), ("masło", "10", "g"))
    assert _check_and_save(client, data).status_code == 303
    (snack,) = store.snacks(today, today)
    page = client.get(f"/wpis?dzien={today.isoformat()}&osoba=1&slot=przekaska&id={snack.id}")
    assert 'name="tez"' not in page.text
    edit = _fields(page)
    refused = _check_and_save(client, _rows(edit, ("masło", "20", "g")), tez="1", mnoznik="1")
    assert refused.status_code == 200 and "Edytowanej przekąski nie można" in refused.text
    assert [s.id for s in store.snacks(today, today)] == [snack.id]


def test_two_snacks_sum_edit_and_delete(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)  # bez planu
    today = date.today()
    assert "Dodaj przekąskę" in client.get("/dzis").text
    for amount in ("10", "20"):
        resp = _check_and_save(client, _rows(_open(client, "przekaska"), ("masło", amount, "g")))
        assert _location(resp)["notice"] == ["ok"]
    first, second = store.snacks(today, today)
    page = client.get("/dzis").text
    assert "222 / " in page and f"&amp;id={first.id}" in page
    assert "222" in client.get(f"/bilans?tydzien={_week().isoformat()}").text
    assert "Brak posiłków" not in page

    url = f"/wpis?dzien={today.isoformat()}&osoba=1&slot=przekaska&id={first.id}"
    form = _fields(client.get(url))
    assert (form["id"], form["ilosc0"]) == (str(first.id), "10")
    _submit(client, form | {"ilosc0": "30"}, "zapisz")
    mine = [s for s in store.snacks(today, today) if s.person_id == 1]
    assert [(s.id, round(s.kcal)) for s in mine] == [(first.id, 222), (second.id, 148)]

    wrong = {"dzien": today.isoformat(), "osoba": "2", "id": str(first.id)}
    assert _location(client.post("/dzis/usun-przekaske", data=wrong))["notice"] == ["bad"]
    resp = client.post("/dzis/usun-przekaske", data=wrong | {"osoba": "1"})
    assert resp.headers["location"].startswith("../dzis?")
    assert [s.id for s in store.snacks(today, today) if s.person_id == 1] == [second.id]
    foreign = client.get(url.replace("osoba=1", "osoba=2"))
    assert _location(foreign)["notice"] == ["bad"]


def test_edit_window_for_entries_and_snacks(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    old = date.today() - timedelta(days=8)
    store.save_entries([], [(SnackEntry(None, old, 1, "masło", 74.0, None, None, None), [])])
    (snack,) = store.snacks(old, old)
    page = client.get(f"/dzis?dzien={old.isoformat()}").text
    assert "masło" in page and "Dodaj przekąskę" not in page and "wpis?" not in page
    for slot in ("breakfast", "przekaska"):
        resp = client.get(f"/wpis?dzien={old.isoformat()}&osoba=1&slot={slot}")
        assert _location(resp)["notice"] == ["out_of_window"]
        data = {"dzien": old.isoformat(), "osoba": "1", "slot": slot, "nazwa0": "masło", "ilosc0": "10"}
        assert _location(_submit(client, data | {"jm0": "g"}, "zapisz"))["notice"] == ["out_of_window"]
    data = {"dzien": old.isoformat(), "osoba": "1", "id": str(snack.id)}
    assert _location(client.post("/dzis/usun-przekaske", data=data))["notice"] == ["out_of_window"]
    assert store.snacks(old, old) == [snack] and store.meal_log(old, old) == []


def test_bad_entry_params(tmp_path: Path) -> None:
    client, _ = _own_client(tmp_path)
    today = date.today().isoformat()
    for query in (
        "dzien=zla&osoba=1&slot=breakfast",
        f"dzien={today}&osoba=3&slot=breakfast",
        f"dzien={today}&osoba=1&slot=brunch",
        f"dzien={today}&osoba=1&slot=przekaska&id=x",
    ):
        assert _location(client.get(f"/wpis?{query}"))["notice"] == ["bad"]


def test_shopping_list_unchanged_by_own_entries(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _approve(client)
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    before = shopping.shopping_list(store, settings, _week(), date.today())
    assert _check_and_save(client, _rows(_open(client, "breakfast"), *EGGS)).status_code == 303
    assert _check_and_save(client, _rows(_open(client, "przekaska"), *EGGS)).status_code == 303
    assert shopping.shopping_list(store, settings, _week(), date.today()) == before


def _exact_row(store: Store) -> None:
    store.save_ingredient_nutrition(
        store.upsert_ingredient("xyzzy", None),
        kcal=143.4567,
        protein=12.3456,
        carbs=0.7049,
        fat=None,
        piece_g=None,
        source="table",
        confidence="high",
        status="auto",
    )


def test_adding_piece_weight_keeps_exact_db_values(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _exact_row(store)
    data = _rows(_open(client, "breakfast"), ("xyzzy", "2", "szt"))
    checked = _fields(_submit(client, data, "sprawdz"))
    assert (checked["kcal0"], checked["szt0"]) == ("143,46", "")
    assert _submit(client, checked | {"szt0": "50"}, "zapisz").status_code == 303
    (value,) = store.ingredient_nutrition().values()
    assert (value.kcal, value.protein, value.carbs, value.fat) == (143.4567, 12.3456, 0.7049, None)
    assert (value.piece_g, value.source, value.status) == (50.0, "manual", "approved")
    assert store.meal_log(date.today(), date.today())[0].kcal == pytest.approx(143.4567)


def test_only_the_edited_field_changes(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _exact_row(store)
    data = _rows(_open(client, "breakfast"), ("xyzzy", "100", "g"))
    checked = _fields(_submit(client, data, "sprawdz"))
    again = _fields(_submit(client, checked | {"b0": "13,125"}, "sprawdz"))
    assert (again["b0"], again["kcal0"]) == ("13,125", "143,46")
    assert _submit(client, again, "zapisz").status_code == 303
    (value,) = store.ingredient_nutrition().values()
    assert (value.kcal, value.protein, value.carbs, value.fat) == (143.4567, 13.125, 0.7049, None)


def test_conflicting_corrections_of_one_ingredient_are_rejected(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _exact_row(store)
    data = _rows(_open(client, "breakfast"), ("xyzzy", "100", "g"), ("xyzzy", "50", "g"))
    checked = _fields(_submit(client, data, "sprawdz"))
    page = _submit(client, checked | {"kcal0": "150", "kcal1": "160"}, "zapisz")
    assert page.status_code == 200 and "różne poprawione wartości" in page.text
    assert (_fields(page)["kcal0"], _fields(page)["kcal1"]) == ("150", "160")
    assert store.meal_log(date.today(), date.today()) == []
    (value,) = store.ingredient_nutrition().values()
    assert (value.kcal, value.source) == (143.4567, "table")


def _save_template(
    client: TestClient, name: str, *rows: tuple[str, str, str], slot: str = "breakfast"
) -> httpx.Response:
    data = _rows(_open(client, slot), *rows) | {"nazwa_szablonu": name}
    checked = _fields(_submit(client, data, "sprawdz")) | {"nazwa_szablonu": name}
    return _submit(client, checked, "szablon")


def _apply(client: TestClient, template_id: int, slot: str = "breakfast", **extra: str) -> httpx.Response:
    data = {"dzien": date.today().isoformat(), "osoba": "1", "slot": slot, "szablon": str(template_id)}
    return client.post("/dzis/szablon", data=data | extra)


def _nothing_logged(store: Store) -> bool:
    today = date.today()
    return store.meal_log(today, today) == [] and store.snacks(today, today) == []


def test_save_template_writes_no_log(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    assert "Z szablonu" not in client.get("/dzis").text
    page = _save_template(client, "  Moja   jajecznica ", *EGGS)
    assert page.status_code == 200 and "Zapisano szablon „Moja jajecznica”" in page.text
    form = _fields(page)
    assert (form["nazwa0"], form["ilosc0"], form["nazwa_szablonu"]) == ("jajko", "3", "Moja jajecznica")
    assert "z bazy" in page.text
    assert _nothing_logged(store)
    (template,) = store.own_meals()
    assert (template.name, template.slot) == ("Moja jajecznica", "breakfast")
    assert [(i.name, i.amount, i.unit) for i in store.own_meal_items(template.id)] == [
        ("jajka", 3.0, "szt"),
        ("masło", 10.0, "g"),
    ]
    assert {r.source for r in store.ingredient_nutrition().values()} == {"table"}
    assert "Z szablonu" in client.get("/dzis").text


def test_save_template_runs_the_same_checks_as_save(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    data = _rows(_open(client, "breakfast"), *EGGS) | {"nazwa_szablonu": "Jajecznica"}
    first = _submit(client, data, "szablon")  # wartości z automatu: najpierw tylko podgląd
    assert "Nic nie zapisano" in first.text and store.own_meals() == []
    checked = _fields(first)
    assert checked["nazwa_szablonu"] == "Jajecznica"
    for name in ("   ", "x" * 81):
        page = _submit(client, checked | {"nazwa_szablonu": name}, "szablon")
        assert page.status_code == 200 and 'role="alert"' in page.text
        assert store.own_meals() == [] and store.ingredient_nutrition() == {}
    # „też dla” i mnożnik nie mają znaczenia dla szablonu
    assert "Zapisano szablon" in _submit(client, checked | {"tez": "1", "mnoznik": "x"}, "szablon").text
    assert len(store.own_meals()) == 1 and _nothing_logged(store)


def test_same_name_overwrites_template(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, "Śniadanie łąkowe", *EGGS)
    _save_template(client, "ŚNIADANIE  ŁĄKOWE", ("masło", "25", "g"))
    (template,) = store.own_meals()
    assert (template.name, template.slot) == ("ŚNIADANIE ŁĄKOWE", "breakfast")
    assert [(i.name, i.amount) for i in store.own_meal_items(template.id)] == [("masło", 25.0)]


def test_apply_template_to_slot_and_snack_with_multiplier(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Jajecznica", *EGGS)
    (template,) = store.own_meals()
    before = store.ingredient_nutrition()
    kcal, protein = _expected_eggs()

    resp = _apply(client, template.id, mnoznik="1,5")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("../dzis?")
    assert _location(resp)["notice"] == ["ok"]
    (row,) = store.meal_log(today, today)
    assert (row.title, row.status) == ("Jajecznica", "substitute")
    assert (row.kcal, row.protein) == (pytest.approx(1.5 * kcal), pytest.approx(1.5 * protein))
    assert [i.amount for i in store.meal_log_items(today, 1, "breakfast")] == [4.5, 15.0]

    assert _location(_apply(client, template.id, "przekaska", mnoznik=""))["notice"] == ["ok"]
    (snack,) = store.snacks(today, today)
    assert (snack.title, snack.kcal) == ("Jajecznica", pytest.approx(kcal))
    # z ``id`` nadpisuje przekąskę
    _apply(client, template.id, "przekaska", id=str(snack.id), mnoznik="2")
    (again,) = store.snacks(today, today)
    assert (again.id, again.kcal) == (snack.id, pytest.approx(2 * kcal))
    assert store.ingredient_nutrition() == before


def test_template_list_puts_current_slot_first(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    butter = ("masło", "10", "g")
    for name, slot in (("Zupa", "breakfast"), ("Baton", "przekaska"), ("Łosoś", "breakfast")):
        _save_template(client, name, butter, slot=slot)
    _save_template(client, "Arbuz", butter, slot="przekaska")
    for slot, expected in (
        ("breakfast", ["Łosoś", "Zupa", "Arbuz", "Baton"]),
        ("przekaska", ["Arbuz", "Baton", "Łosoś", "Zupa"]),
    ):
        text = client.get(f"/wpis?dzien={date.today().isoformat()}&osoba=1&slot={slot}").text
        section = text[text.index('id="dz-apply"') :]
        assert sorted(expected, key=lambda n: section.index(f">{n}</button>")) == expected


def test_delete_template_keeps_log_and_load_fills_rows(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Jajecznica", *EGGS)
    (template,) = store.own_meals()
    _apply(client, template.id)
    _apply(client, template.id, "przekaska")
    url = f"/wpis?dzien={today.isoformat()}&osoba=2&slot=przekaska"
    page = client.get(f"{url}&szablon={template.id}")
    form = _fields(page)
    assert (form["nazwa_szablonu"], form["nazwa0"], form["ilosc0"], form["jm0"]) == (
        "Jajecznica",
        "jajka",
        "3",
        "szt",
    )
    assert (form["nazwa1"], form["ilosc1"]) == ("masło", "10")
    assert _location(client.get(f"{url}&szablon=999"))["notice"] == ["bad"]

    target = {"dzien": today.isoformat(), "osoba": "1", "slot": "breakfast"}
    resp = client.post("/wpis/usun-szablon", data=target | {"szablon": str(template.id)})
    assert resp.status_code == 303
    assert resp.headers["location"] == f"../wpis?dzien={today.isoformat()}&osoba=1&slot=breakfast"
    assert store.own_meals() == [] and store.own_meal_items(template.id) == []
    assert len(store.meal_log(today, today)) == 1 and len(store.snacks(today, today)) == 1
    gone = client.post("/wpis/usun-szablon", data=target | {"szablon": str(template.id)})
    assert _location(gone)["notice"] == ["bad"]


def test_template_without_piece_weight_is_not_logged(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _exact_row(store)  # wartości są, wagi sztuki brak
    store.save_own_meal("Bez wagi", "breakfast", [TemplateItem("xyzzy", 2, "szt")])
    (template,) = store.own_meals()
    page = _apply(client, template.id, mnoznik="3")
    assert page.status_code == 200 and "podaj wagę sztuki" in page.text
    assert "Nic nie zapisano" in page.text and 'action="../wpis"' in page.text
    # wiersze przemnożone, więc nazwa pusta: zapis szablonu nie nadpisze go przypadkiem
    form = _fields(page)
    assert (form["ilosc0"], form["nazwa_szablonu"]) == ("6", "")
    assert _nothing_logged(store)
    (value,) = store.ingredient_nutrition().values()
    assert (value.kcal, value.piece_g, value.source) == (143.4567, None, "table")


@pytest.mark.parametrize(
    "change",
    [
        {"mnoznik": "0"},
        {"mnoznik": "6"},
        {"mnoznik": "x"},
        {"mnoznik": "nan"},
        {"szablon": "999"},
        {"szablon": "x"},
        {"szablon": ""},
        {"id": "x"},
        {"osoba": "3"},
        {"dzien": "zla"},
    ],
)
def test_bad_template_post_writes_nothing(tmp_path: Path, change: dict[str, str]) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, "Masło", ("masło", "10", "g"))
    (template,) = store.own_meals()
    assert _location(_apply(client, template.id, **change))["notice"] == ["bad"]
    assert _nothing_logged(store)


def test_apply_template_leaves_dictionary_untouched(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _exact_row(store)
    data = _rows(_open(client, "breakfast"), ("xyzzy", "100", "g"))
    checked = _fields(_submit(client, data, "sprawdz"))
    _submit(client, checked | {"b0": "13", "nazwa_szablonu": "Ręczny"}, "szablon")
    (template,) = store.own_meals()
    before = store.ingredient_nutrition()
    (value,) = before.values()
    assert (value.source, value.status) == ("manual", "approved")
    assert _location(_apply(client, template.id, mnoznik="2"))["notice"] == ["ok"]
    assert store.ingredient_nutrition() == before


def test_template_over_limit_after_multiplier_is_not_logged(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, "Dużo masła", ("masło", "500", "g"))
    (template,) = store.own_meals()
    page = _apply(client, template.id, mnoznik="5")
    assert page.status_code == 200 and 'role="alert"' in page.text
    assert _nothing_logged(store)


def test_template_name_is_escaped(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, '<script>"x"</script>', ("masło", "10", "g"))
    assert len(store.own_meals()) == 1
    for url in ("/dzis", f"/wpis?dzien={date.today().isoformat()}&osoba=1&slot=breakfast"):
        text = client.get(url).text
        assert "&lt;script&gt;" in text and "<script>" not in text


MEAL: list[dict[str, object]] = [{"skladnik": "jajko", "gramy": 180}, {"skladnik": "masło", "gramy": 10}]


def _describing_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: list[dict[str, object]] | None
) -> tuple[TestClient, Store, list[list[str]]]:
    calls: list[list[str]] = []

    def ask(names: list[str]) -> list[dict[str, object]] | None:
        calls.append(names)
        return reply

    monkeypatch.setattr(own_meals, "default_describer", lambda settings: ask)
    client, store = _own_client(tmp_path)
    return client, store, calls


def _describe(client: TestClient, data: dict[str, str], text: str = "3 jajka na maśle") -> httpx.Response:
    return _submit(client, data | {"opis": text}, "opisz")


def test_description_fills_rows_and_only_save_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, store, calls = _describing_client(tmp_path, monkeypatch, MEAL)
    today = date.today()
    first = client.get(f"/wpis?dzien={today.isoformat()}&osoba=1&slot=breakfast")
    assert "Opisz posiłek" in first.text and 'maxlength="300"' in first.text
    assert 'value="opisz"' in first.text
    names = set(store.ingredient_names().values())

    page = _describe(client, _fields(first))
    assert calls == [["3 jajka na maśle"]]
    form = _fields(page)
    assert (form["nazwa0"], form["ilosc0"], form["jm0"]) == ("jajko", "180", "g")
    assert (form["nazwa1"], form["ilosc1"], form["jm1"]) == ("masło", "10", "g")
    assert form["dla0"] == "jajka" and "nazwa2" not in form
    assert form["opis"] == ""
    assert "Razem:" in page.text and "z tabeli" in page.text and "Pominięto" not in page.text
    assert _nothing_logged(store)
    assert store.ingredient_nutrition() == {}
    assert set(store.ingredient_names().values()) == names

    assert _submit(client, form, "zapisz").status_code == 303
    (row,) = store.meal_log(today, today)
    assert row.title == "jajka, masło" and row.kcal > 0


def test_description_appends_after_filled_rows_and_keeps_other_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, store, _ = _describing_client(tmp_path, monkeypatch, MEAL)
    data = _open(client, "breakfast") | {"nazwa1": "masło", "ilosc1": "5", "jm1": "g"}
    data |= {"mnoznik": "1,5", "nazwa_szablonu": "Moje", "tez": "1"}
    form = _fields(_describe(client, data))
    assert [(form[f"nazwa{i}"], form[f"ilosc{i}"]) for i in range(3)] == [
        ("masło", "5"),
        ("jajko", "180"),
        ("masło", "10"),
    ]
    assert "nazwa3" not in form
    assert (form["mnoznik"], form["nazwa_szablonu"], form["tez"]) == ("1,5", "Moje", "1")
    assert _nothing_logged(store)


def test_description_reports_skipped_items_and_row_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = [*MEAL, {"skladnik": "ser", "gramy": -1}, {"skladnik": "ser", "gramy": 10**400}]
    client, store, _ = _describing_client(tmp_path, monkeypatch, reply)
    page = _describe(client, _open(client, "breakfast"))
    assert "Pominięto pozycji z opisu: 2 (ser, ser)." in page.text
    assert _fields(page)["nazwa1"] == "masło"

    full = _rows(_open(client, "breakfast"), *[("masło", "1", "g")] * 19)
    page = _describe(client, full)
    form = _fields(page)
    assert form["nazwa19"] == "jajko" and "nazwa20" not in form
    assert "Pominięto pozycji z opisu: 3 (ser, ser, masło)." in page.text and form["opis"] == ""

    full = _rows(_open(client, "breakfast"), *[("masło", "1", "g")] * 20)
    page = _describe(client, full, "coś jeszcze")
    assert "Pominięto pozycji z opisu: 4 (ser, ser, jajko, masło)." in page.text
    assert _fields(page)["opis"] == "coś jeszcze"  # nic nie dopisano: opis zostaje
    assert _nothing_logged(store)


@pytest.mark.parametrize(
    ("reply", "text", "message", "asked"),
    [
        (None, "kanapka", "AI jest teraz niedostępne", 1),
        ([], "kanapka", "Nie udało się odczytać", 1),
        ([{"skladnik": "ser", "gramy": True}], "kanapka", "Nie udało się odczytać", 1),
        (MEAL, "   ", "Wpisz opis posiłku", 0),
        (MEAL, "x" * 301, "maks. 300 znaków", 0),
    ],
)
def test_description_error_keeps_everything(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reply: list[dict[str, object]] | None,
    text: str,
    message: str,
    asked: int,
) -> None:
    client, store, calls = _describing_client(tmp_path, monkeypatch, reply)
    data = _rows(_open(client, "breakfast"), ("masło", "10", "g"))
    data |= {"mnoznik": "2", "nazwa_szablonu": "Moje"}
    page = _describe(client, data, text)
    assert page.status_code == 200 and 'role="alert"' in page.text and message in page.text
    form = _fields(page)
    assert (form["nazwa0"], form["ilosc0"], form["opis"]) == ("masło", "10", text)
    assert (form["mnoznik"], form["nazwa_szablonu"]) == ("2", "Moje")
    assert len(calls) == asked
    assert _nothing_logged(store)


def test_description_survives_other_actions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, store, calls = _describing_client(tmp_path, monkeypatch, MEAL)
    data = _rows(_open(client, "breakfast"), ("masło", "10", "g")) | {"opis": "kanapka"}
    for action in ("sprawdz", "wiecej", "zapisz", "szablon"):
        assert _fields(_submit(client, data, action))["opis"] == "kanapka"
    assert _fields(_submit(client, data | {"ilosc0": "0"}, "zapisz"))["opis"] == "kanapka"
    assert calls == [] and _nothing_logged(store)


def test_description_hidden_without_llm(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    page = client.get(f"/wpis?dzien={date.today().isoformat()}&osoba=1&slot=breakfast")
    assert "Opisz posiłek" not in page.text
    assert "<textarea" not in page.text and 'value="opisz"' not in page.text
    data = _rows(_fields(page), ("masło", "10", "g"))
    resp = _describe(client, data)
    assert resp.status_code == 200 and "AI nie jest skonfigurowane" in resp.text
    assert _fields(resp)["nazwa0"] == "masło" and "dla0" not in _fields(resp)
    assert _nothing_logged(store)


def test_described_ingredient_name_is_escaped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reply: list[dict[str, object]] = [{"skladnik": '<script>"x"</script>', "gramy": 10}]
    client, _, _ = _describing_client(tmp_path, monkeypatch, reply)
    page = _describe(client, _open(client, "breakfast"), "</textarea><script>")
    assert "&lt;script&gt;" in page.text and "<script>" not in page.text
    data = _open(client, "breakfast")
    page = _describe(client, data, "</textarea><script>" + "x" * 300)
    assert "&lt;/textarea&gt;" in page.text and "<script>" not in page.text


def test_dzis_shows_steps_goal_next_to_steps(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store)
    day = date.today()
    row = ActivityDay(day, 2100, None, None, 4210, 30, True, None, False, 0, 4610)
    store.upsert_activity_days(1, [row])
    text = " ".join(client.get("/dzis").text.split())
    assert "Spalone wg Garmina: 2100 kcal · kroki: 4210 / 4610 · aktywność: 30 min</p>" in text


@pytest.mark.parametrize("back", [0, 3])
def test_dzis_without_eaten_shows_burned_but_no_difference(tmp_path: Path, back: int) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store)
    day = date.today() - timedelta(days=back)
    row = ActivityDay(day, 2100, None, None, 4000, 30, True, None, back > 0, 0)
    store.upsert_activity_days(1, [row])
    text = " ".join(client.get(f"/dzis?dzien={day.isoformat()}").text.split())
    assert "Spalone wg Garmina: 2100 kcal · kroki: 4000 · aktywność: 30 min</p>" in text
    assert "zjedzone − spalone" not in text


def test_bilans_day_without_eaten_has_no_difference(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _link(store)
    week = _week() - timedelta(days=7)
    store.upsert_activity_days(1, [_activity(week, 2400)])
    rows = _bilans_rows(client.get(f"/bilans?tydzien={week.isoformat()}").text)
    assert rows[list(rows)[1]][1] == "2400"
    assert rows["Tydzień"][1] == "—"


def test_save_after_snack_vanished_shows_message_not_500(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _own_client(tmp_path)

    def vanished(self: Store, *args: object, **kwargs: object) -> None:
        raise SnackNotFound("przekąska zniknęła")

    monkeypatch.setattr(Store, "save_entries", vanished)
    page = _check_and_save(client, _rows(_open(client, "breakfast"), *EGGS))
    assert page.status_code == 200
    assert "Nic nie zapisano. Ta przekąska już nie istnieje." in page.text


def test_template_name_taken_in_other_meal_is_refused_and_nothing_changes(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    assert "Zapisano szablon" in _save_template(client, "Moja jajecznica", *EGGS).text
    [template] = store.own_meals()
    items_before = store.own_meal_items(template.id)
    page = _save_template(client, "moja  JAJECZNICA", ("masło", "5", "g"), slot="przekaska")
    assert page.status_code == 200
    assert "Szablon „Moja jajecznica” już jest w posiłku „śniadanie”. Wybierz inną nazwę." in page.text
    assert [(m.name, m.slot) for m in store.own_meals()] == [("Moja jajecznica", "breakfast")]
    assert store.own_meal_items(template.id) == items_before


def test_edit_entry_from_template_keeps_template_title(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Moja jajecznica", *EGGS)
    [template] = store.own_meals()
    _apply(client, template.id)
    [entry] = [e for e in store.meal_log(today, today) if e.slot == "breakfast"]
    assert entry.title == "Moja jajecznica"
    swapped = (("masło", "10", "g"), ("jajko", "2", "szt"))
    _check_and_save(client, _rows(_open(client, "breakfast"), *swapped))
    [entry] = [e for e in store.meal_log(today, today) if e.slot == "breakfast"]
    assert entry.title == "Moja jajecznica"
    assert [i.name for i in store.meal_log_items(today, 1, "breakfast")] == ["masło", "jajka"]

    _apply(client, template.id, slot="przekaska")
    [snack] = store.snacks(today, today)
    assert snack.title == "Moja jajecznica"
    _check_and_save(client, _rows(_open(client, "przekaska"), *swapped) | {"id": str(snack.id)})
    [snack] = store.snacks(today, today)
    assert snack.title == "Moja jajecznica"
    assert [i.name for i in store.snack_items(snack.id)] == ["masło", "jajka"]


def test_regular_entry_gets_new_automatic_title_after_ingredient_change(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _check_and_save(client, _rows(_open(client, "breakfast"), *EGGS))
    [entry] = [e for e in store.meal_log(today, today) if e.slot == "breakfast"]
    assert entry.title == "jajka, masło"
    _check_and_save(client, _rows(_open(client, "breakfast"), ("masło", "10", "g"), ("jajko", "3", "szt")))
    [entry] = [e for e in store.meal_log(today, today) if e.slot == "breakfast"]
    assert entry.title == "masło, jajka"

    _check_and_save(client, _rows(_open(client, "przekaska"), *EGGS))
    [snack] = store.snacks(today, today)
    assert snack.title == "jajka, masło"
    data = _rows(_open(client, "przekaska"), ("masło", "10", "g"), ("jajko", "3", "szt"))
    _check_and_save(client, data | {"id": str(snack.id)})
    [snack] = store.snacks(today, today)
    assert snack.title == "masło, jajka"


def test_other_lookup_error_on_save_is_not_reported_as_vanished_snack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _own_client(tmp_path)
    data = _rows(_open(client, "breakfast"), *EGGS)

    def broken(self: Store, *args: object, **kwargs: object) -> None:
        raise KeyError("inny błąd")

    monkeypatch.setattr(Store, "save_entries", broken)
    with pytest.raises(KeyError):
        _check_and_save(client, data)


@pytest.mark.parametrize("slot", ["breakfast", "przekaska"])
def test_replacing_all_ingredients_gives_automatic_title(tmp_path: Path, slot: str) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, "Moja jajecznica", *EGGS)
    [template] = store.own_meals()
    _apply(client, template.id, slot=slot)
    data = _rows(_open(client, slot), ("xyzzy", "100", "g"), ("", "", "g"))  # drugi wiersz wyczyszczony
    if slot == "przekaska":
        data |= {"id": str(_title_and_id(store, slot)[1])}
    _exact_row(store)
    _check_and_save(client, data)
    assert _title_and_id(store, slot)[0] == "xyzzy"


@pytest.mark.parametrize("slot", ["breakfast", "przekaska"])
def test_partly_common_ingredients_keep_title(tmp_path: Path, slot: str) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, "Moja jajecznica", *EGGS)
    [template] = store.own_meals()
    _apply(client, template.id, slot=slot)
    _exact_row(store)
    data = _rows(_open(client, slot), ("masło", "10", "g"), ("xyzzy", "100", "g"))
    if slot == "przekaska":
        data |= {"id": str(_title_and_id(store, slot)[1])}
    _check_and_save(client, data)
    assert _title_and_id(store, slot)[0] == "Moja jajecznica"


@pytest.mark.parametrize("slot", ["breakfast", "przekaska"])
def test_loaded_template_name_replaces_old_title(tmp_path: Path, slot: str) -> None:
    client, store = _own_client(tmp_path)
    _save_template(client, "Moja jajecznica", *EGGS)
    _save_template(client, "Samo masło", ("masło", "20", "g"))
    templates = {t.name: t.id for t in store.own_meals()}
    _apply(client, templates["Moja jajecznica"], slot=slot)
    url = f"/wpis?dzien={date.today().isoformat()}&osoba=1&slot={slot}"
    if slot == "przekaska":
        url += f"&id={_title_and_id(store, slot)[1]}"
    form = _fields(client.get(f"{url}&szablon={templates['Samo masło']}"))
    _check_and_save(client, form)
    assert _title_and_id(store, slot)[0] == "Samo masło"


def test_unsaved_template_name_does_not_become_entry_title(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _check_and_save(client, _rows(_open(client, "breakfast"), *EGGS) | {"nazwa_szablonu": "Niezapisany"})
    assert _title_and_id(store, "breakfast")[0] == "jajka, masło"


def _title_and_id(store: Store, slot: str) -> tuple[str, int | None]:
    today = date.today()
    if slot == "przekaska":
        [snack] = store.snacks(today, today)
        return snack.title, snack.id
    [entry] = [e for e in store.meal_log(today, today) if e.slot == slot]
    return entry.title, None


def test_loaded_template_names_the_entry(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Jajecznica", *EGGS)
    (template,) = store.own_meals()
    url = f"/wpis?dzien={today.isoformat()}&osoba=1&slot=breakfast&szablon={template.id}"
    form = _fields(client.get(url))
    assert form["wczytany_szablon"] == "Jajecznica"
    _check_and_save(client, form)
    (row,) = store.meal_log(today, today)
    assert row.title == "Jajecznica"


def test_loaded_template_name_ignores_case(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Jajecznica", *EGGS)
    (template,) = store.own_meals()
    form = _fields(
        client.get(f"/wpis?dzien={today.isoformat()}&osoba=1&slot=breakfast&szablon={template.id}")
    )
    _check_and_save(client, form | {"nazwa_szablonu": "  JAJECZNICA "})
    (row,) = store.meal_log(today, today)
    assert row.title == "Jajecznica"


def test_renamed_loaded_template_gets_automatic_title(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Jajecznica", *EGGS)
    (template,) = store.own_meals()
    form = _fields(
        client.get(f"/wpis?dzien={today.isoformat()}&osoba=1&slot=breakfast&szablon={template.id}")
    )
    _check_and_save(client, form | {"nazwa_szablonu": "Inna"})
    (row,) = store.meal_log(today, today)
    assert row.title != "Jajecznica"


def test_typed_existing_template_name_gets_automatic_title(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    today = date.today()
    _save_template(client, "Jajecznica", *EGGS)
    data = _rows(_open(client, "breakfast"), *EGGS) | {"nazwa_szablonu": "Jajecznica"}
    _check_and_save(client, data)
    (row,) = store.meal_log(today, today)
    assert row.title != "Jajecznica"


def test_saved_template_becomes_loaded_name(tmp_path: Path) -> None:
    client, _ = _own_client(tmp_path)
    page = _save_template(client, "Moja jajecznica", *EGGS)
    assert _fields(page)["wczytany_szablon"] == "Moja jajecznica"


def test_failed_template_entry_names_template(tmp_path: Path) -> None:
    client, store = _own_client(tmp_path)
    _exact_row(store)  # wartości są, wagi sztuki brak
    store.save_own_meal("Bez wagi", "breakfast", [TemplateItem("xyzzy", 2, "szt")])
    (template,) = store.own_meals()
    page = _apply(client, template.id, mnoznik="3")
    assert "Nic nie zapisano (szablon „Bez wagi”). " in page.text
