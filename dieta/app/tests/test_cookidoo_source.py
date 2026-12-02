"""Konektor ``dieta.sources.cookidoo`` i jego miejsce w potoku (fałszywy klient, bez sieci)."""

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from dieta import pipeline
from dieta.catalog import CrawlResult
from dieta.cookidoo import CookidooAbort, CookidooError, CookidooLoginBlocked
from dieta.pipeline import default_crawl_runner, run_catalog
from dieta.settings import Settings
from dieta.sources.base import RawIngredient, Recipe
from dieta.sources.cookidoo import MAX_LEVELS, SEARCH_CATEGORIES, CookidooSource, SearchHit
from dieta.store import CookidooAccount, RecipeMeta, Store
from dieta.zakupy_client import Purchase

TODAY = date(2026, 12, 2)
BASE = "https://cookidoo.pl/recipes/recipe/pl/"
CURSOR = "cookidoo_search_page"


def _nutrition(quantity: int, unit: str, **values: float) -> list[dict[str, Any]]:
    return [
        {
            "name": "",
            "recipe_nutritions": [
                {
                    "quantity": quantity,
                    "unit_notation": unit,
                    "nutritions": [{"type": k, "number": v, "unittype": "g"} for k, v in values.items()],
                }
            ],
        }
    ]


def _details(rid: str = "r1", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": rid,
        "name": "Zupa A",
        "url": "https://example.org/x",
        "image": "https://example.org/a.jpg",
        "serving_size": 4,
        "total_time": 2700,
        "categories": [{"id": "c", "name": "Zupy", "notes": ""}],
        "ingredients": [
            {"id": "1", "name": "marchewki, obranej", "description": "600 g"},
            {"id": "2", "name": "oregano suszonego", "description": "0.5 łyżeczki"},
            {"id": "3", "name": "wody", "description": "100 - 120 g"},
            {"id": "4", "name": "cebuli", "description": "1"},
            {"id": "5", "name": "soli", "description": ""},
        ],
        "nutrition_groups": _nutrition(1, "porcję", kcal=320, protein=11, fat=9, carb2=40),
    }
    return {**base, **over}


class FakeClient:
    def __init__(
        self,
        custom: list[str] | None = None,
        managed: list[str] | None = None,
        search: dict[tuple[str, int], list[str]] | None = None,
        errors: dict[str, Exception] | None = None,
        queries: dict[tuple[str, int], list[str]] | None = None,
    ) -> None:
        self.custom = custom or []
        self.managed = managed or []
        self.categories = search or {}
        self.queries = queries or {}
        self.searched: list[tuple[str, int, str | None]] = []
        self.errors = errors or {}
        self.pages: list[int] = []
        self.fetched: list[str] = []
        self.closed = 0

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed += 1

    def _page_error(self, key: str, on_error: Any) -> None:
        """``errors[key]`` = nieudana jedna strona kolekcji (reszta stron dochodzi)."""
        if key in self.errors:
            on_error(self.errors[key])

    def custom_recipe_ids(self, on_error: Any = None) -> list[str]:
        if "list" in self.errors:
            raise self.errors["list"]
        self._page_error("custom_page", on_error)
        return self.custom

    def managed_recipe_ids(self, on_error: Any = None) -> list[str]:
        if "managed" in self.errors:
            raise self.errors["managed"]
        self._page_error("managed_page", on_error)
        return self.managed

    def search_ids(self, category_id: str, page: int) -> list[str]:
        self.pages.append(page)
        category = category_id.removeprefix("VrkNavCategory-RPF-")
        if f"search:{category}" in self.errors:
            raise self.errors[f"search:{category}"]
        return self.categories.get((category, page), [])

    def search(self, query: str, page: int = 0, *, ratings: str | None = None) -> list[SearchHit]:
        self.searched.append((query, page, ratings))
        if f"query:{query}" in self.errors:
            raise self.errors[f"query:{query}"]
        ids = self.queries.get((query, page), [])
        return [SearchHit(rid, f"Przepis {rid}", None, BASE + rid) for rid in ids]

    def details(self, recipe_id: str) -> dict[str, Any]:
        self.fetched.append(recipe_id)
        if recipe_id in self.errors:
            raise self.errors[recipe_id]
        return _details(recipe_id)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "d.db")


def _ids(urls: list[str]) -> list[str]:
    assert all(u.startswith(BASE) for u in urls)
    return [u.removeprefix(BASE) for u in urls]


def _list(source: CookidooSource) -> list[str]:
    return _ids(source.list_urls(fetch=source.fetch))


def _known(store: Store, rid: str) -> None:
    recipe = Recipe("cookidoo", BASE + rid, rid, BASE + rid, None, 1, 1, 1, 1, 1, 1, (), None, ())
    store.upsert_recipe(recipe, RecipeMeta("lunch", 1, False, "rule"))


def test_categories() -> None:
    assert SEARCH_CATEGORIES == tuple(
        f"VrkNavCategory-RPF-{n}" for n in ("019", "002", "004", "005", "006", "001", "020")
    )


def test_url_order_dedup_and_foreign_ids(store: Store) -> None:
    client = FakeClient(
        custom=["r1", "01WLASNY", "r2"],
        managed=["r10", "r11", "r1", "r12"],
        search={("019", 0): ["r20", "r21"], ("002", 0): ["r30", "r2"], ("020", 0): ["r40"]},
    )
    source = CookidooSource(client, store)
    assert source.name == "cookidoo"
    assert source.prefetched(BASE + "r1") is None
    # wyszukiwanie przeplatane po kategoriach: r20, r30, r40, r21, r2
    assert _list(source) == ["r1", "r2", "r10", "r20", "r11", "r30", "r40", "r12", "r21"]
    assert _list(source) == _list(source)
    assert set(client.pages) == {0}  # poziom z nieznanymi id: kursor stoi
    assert store.get_meta(CURSOR) in (None, "0")


def test_cursor_moves_past_known_levels(store: Store) -> None:
    client = FakeClient(search={("019", 0): ["r1"], ("002", 0): ["r2"], ("019", 1): ["r3", "r4"]})
    _known(store, "r1")
    store.set_meta(f"crawl_skip:cookidoo:{BASE}r2", TODAY.isoformat())
    assert _list(CookidooSource(client, store)) == ["r1", "r2", "r3", "r4"]
    assert store.get_meta(CURSOR) == "1"
    client.pages.clear()
    _known(store, "r3")  # r4 nadal nieznany: kursor nie przeskakuje
    assert _list(CookidooSource(client, store)) == ["r3", "r4"]
    assert store.get_meta(CURSOR) == "1" and set(client.pages) == {1}


def test_cursor_reads_at_most_three_levels(store: Store) -> None:
    client = FakeClient(search={("019", p): [f"r{p}"] for p in range(6)})
    for p in range(6):
        _known(store, f"r{p}")
    assert _list(CookidooSource(client, store)) == ["r0", "r1", "r2"]
    assert store.get_meta(CURSOR) == "3" and sorted(set(client.pages)) == [0, 1, 2]


def test_empty_level_resets_cursor(store: Store) -> None:
    store.set_meta(CURSOR, "5")
    client = FakeClient(custom=["r1"])
    assert _list(CookidooSource(client, store)) == ["r1"]
    assert store.get_meta(CURSOR) == "0" and set(client.pages) == {5}


def test_fetch_returns_details_json(store: Store) -> None:
    client = FakeClient()
    source = CookidooSource(client, store)
    assert json.loads(source.fetch(BASE + "r7"))["id"] == "r7"
    assert client.fetched == ["r7"]


def _parse(store: Store, **over: Any) -> Recipe | None:
    return CookidooSource(FakeClient(), store).parse(BASE + "r1", json.dumps(_details(**over)))


def test_parse_per_portion(store: Store) -> None:
    r = _parse(store)
    assert r is not None
    assert (r.source, r.source_id, r.url, r.title) == ("cookidoo", BASE + "r1", BASE + "r1", "Zupa A")
    assert (r.servings, r.minutes, r.image) == (4, 45, "https://example.org/a.jpg")
    assert (r.kcal, r.protein, r.fat, r.carbs, r.kcal_100g) == (320, 11, 9, 40, None)
    assert r.tags == ("thermomix", "Zupy") and r.category_hint == "obiad"


@pytest.mark.parametrize("unit", ["sztukę", "kawałek", "kromkę", "porcja", "porcje"])
def test_parse_other_units(store: Store, unit: str) -> None:
    r = _parse(store, nutrition_groups=_nutrition(1, unit, kcal=90))
    assert r is not None and (r.kcal, r.protein) == (90, None)


def test_parse_per_100g_keeps_only_kcal_100g(store: Store) -> None:
    r = _parse(store, nutrition_groups=_nutrition(100, "g", kcal=150, protein=5, fat=4, carb2=20))
    assert r is not None
    assert (r.kcal, r.protein, r.carbs, r.fat, r.kcal_100g) == (None, None, None, None, 150)


@pytest.mark.parametrize("groups", [[], _nutrition(1, "g", kcal=150), _nutrition(2, "porcję", kcal=150)])
def test_parse_without_usable_kcal(store: Store, groups: list[dict[str, Any]]) -> None:
    r = _parse(store, nutrition_groups=groups, serving_size=0, total_time=0)
    assert r is not None
    assert (r.kcal, r.kcal_100g, r.servings, r.minutes) == (None, None, None, None)


def test_parse_ingredients(store: Store) -> None:
    r = _parse(store)
    assert r is not None
    assert r.ingredients == (
        RawIngredient("600 g marchewki, obranej", 600, "g", "marchewki"),
        RawIngredient("0.5 łyżeczki oregano suszonego", 0.5, "łyżeczki", "oregano suszonego"),
        RawIngredient("100 - 120 g wody", 100, "g", "wody"),
        RawIngredient("1 cebuli", 1, None, "cebuli"),
        RawIngredient("soli", None, None, "soli"),
    )


def test_parse_without_ingredients_is_none(store: Store) -> None:
    assert _parse(store, ingredients=[]) is None


@pytest.mark.parametrize(
    ("category", "hint"),
    [
        ("Śniadanie", "śniadanie"),
        ("Dania główne - wegetariańskie", "obiad"),
        ("Przekąski", "przekąska"),
        ("Desery i słodycze", "deser"),
        ("Wypieki - słodkie", "deser"),
        ("Napoje", None),
    ],
)
def test_category_hint(store: Store, category: str, hint: str | None) -> None:
    r = _parse(store, categories=[{"id": "c", "name": category, "notes": ""}])
    assert r is not None and r.category_hint == hint


# --- stale błędny przepis ---------------------------------------------------------------------------


def _fail(store: Store, rid: str, day: date, error: Exception | None = None) -> None:
    client = FakeClient(errors={rid: error or CookidooError("Cookidoo: błąd")})
    with pytest.raises(CookidooError):
        CookidooSource(client, store, today=day).fetch(BASE + rid)


def test_failed_recipe_goes_to_end_of_list(store: Store) -> None:
    client = FakeClient(custom=["r1", "r2", "r3"], managed=["r4", "r5"])
    _fail(store, "r1", TODAY)
    _fail(store, "r4", TODAY)
    assert _list(CookidooSource(client, store, today=TODAY)) == ["r2", "r3", "r5", "r1", "r4"]


def test_abort_is_not_a_recipe_failure(store: Store) -> None:
    _fail(store, "r1", TODAY, CookidooAbort("Cookidoo: przerwano"))
    assert store.meta_keys("cookidoo_fail:") == set()


def test_third_distinct_day_writes_crawl_skip(store: Store) -> None:
    key = f"crawl_skip:cookidoo:{BASE}r1"
    for day in (0, 0, 0, 1):
        _fail(store, "r1", TODAY + timedelta(days=day))
    assert store.get_meta("cookidoo_fail:r1") == f"2:{(TODAY + timedelta(days=1)).isoformat()}"
    assert store.get_meta(key) is None
    third = TODAY + timedelta(days=5)
    _fail(store, "r1", third)
    assert (store.get_meta(key) or "").split(" ", 1)[0] == third.isoformat()


def test_only_successful_parse_clears_failures(store: Store) -> None:
    _fail(store, "r1", TODAY)
    source = CookidooSource(FakeClient(), store, today=TODAY)
    text = source.fetch(BASE + "r1")
    assert store.meta_keys("cookidoo_fail:") == {"cookidoo_fail:r1"}  # samo pobranie to za mało
    source.parse(BASE + "r1", text)
    assert store.meta_keys("cookidoo_fail:") == set()
    assert _list(CookidooSource(FakeClient(custom=["r1", "r2"]), store)) == ["r1", "r2"]


def test_parse_without_ingredients_clears_failures(store: Store) -> None:
    _fail(store, "r1", TODAY)
    source = CookidooSource(FakeClient(), store, today=TODAY)
    assert source.parse(BASE + "r1", json.dumps(_details(ingredients=[]))) is None
    assert store.meta_keys("cookidoo_fail:") == set()


def test_unparsable_recipe_is_skipped_after_three_days_and_frees_cursor(store: Store, tmp_path: Path) -> None:
    class NoName(FakeClient):
        def details(self, recipe_id: str) -> dict[str, Any]:
            data = super().details(recipe_id)
            if recipe_id == "r1":
                del data["name"]
            return data

    search = {("019", 0): ["r1"], ("019", 1): ["r9"]}
    for day in range(3):
        client = NoName(search=search)
        today = TODAY + timedelta(days=day)
        run_catalog(
            store,
            _settings(tmp_path),
            fetch=lambda url: "",
            ask_ingredients=None,
            ask_meta=None,
            today=today,
            cookidoo_client=lambda c=client: c,
        )
        assert client.fetched == ["r1"]
        assert store.get_meta("cookidoo_fail:r1") == f"{day + 1}:{today.isoformat()}"
    skip = store.get_meta(f"crawl_skip:cookidoo:{BASE}r1") or ""
    assert skip == f"{(TODAY + timedelta(days=2)).isoformat()} KeyError"
    assert "r9" in _list(CookidooSource(NoName(search=search), store))
    assert store.get_meta(CURSOR) == "1"


def test_login_block_is_not_a_recipe_failure(store: Store) -> None:
    _fail(store, "r1", TODAY, CookidooLoginBlocked("Cookidoo: logowanie nieudane"))
    assert store.meta_keys("cookidoo_fail:") == set()


def test_broken_recipes_do_not_starve_source_or_cursor(store: Store, tmp_path: Path) -> None:
    broken = {rid: CookidooError("Cookidoo: błąd") for rid in ("r1", "r2")}
    broken["r3"] = CookidooError("Cookidoo: błąd")
    search = {("019", 0): ["r1", "r2", "r3"], ("019", 1): ["r9"]}
    for day in range(3):
        client = FakeClient(custom=["r1", "r2", "r3", "r4"], search=search, errors=dict(broken))
        today = TODAY + timedelta(days=day)
        run_catalog(
            store,
            _settings(tmp_path),
            fetch=lambda url: "",
            ask_ingredients=None,
            ask_meta=None,
            today=today,
            cookidoo_client=lambda c=client: c,
        )
    assert store.recipe_source_ids("cookidoo") >= {BASE + "r4"}
    assert len(store.meta_keys("crawl_skip:cookidoo:")) == 3
    client = FakeClient(search=search)
    assert "r9" in _list(CookidooSource(client, store, today=TODAY + timedelta(days=3)))


# --- częściowe błędy listowania ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "expected", "cursor"),
    [
        ("search:002", ["r1", "r2", "r3", "r4"], None),  # błąd wyszukiwania: kursor stoi
        ("managed", ["r1", "r3", "r4", "r5"], "1"),  # błąd kolekcji nie wstrzymuje wyszukiwania
        ("managed_page", ["r1", "r2", "r3", "r4", "r5"], "1"),
        ("custom_page", ["r1", "r2", "r3", "r4", "r5"], "1"),
    ],
)
def test_partial_list_error_keeps_rest_and_cursor(
    store: Store, key: str, expected: list[str], cursor: str | None
) -> None:
    client = FakeClient(
        custom=["r1"],
        managed=["r2"],
        search={("019", 0): ["r3"], ("004", 0): ["r4"], ("019", 1): ["r5"]},
        errors={key: CookidooError("Cookidoo: strona nieudana")},
    )
    for rid in ("r3", "r4"):
        _known(store, rid)  # bez błędu kursor przeszedłby dalej
    assert _list(CookidooSource(client, store)) == expected
    assert store.get_meta(CURSOR) == cursor
    assert "strona nieudana" in (store.get_meta("last_crawl_error:cookidoo") or "")


def test_failed_category_in_empty_level_keeps_cursor(store: Store) -> None:
    store.set_meta(CURSOR, "5")
    client = FakeClient(custom=["r1"], errors={"search:019": CookidooError("Cookidoo: błąd")})
    assert _list(CookidooSource(client, store)) == ["r1"]
    assert store.get_meta(CURSOR) == "5"


def test_permanently_broken_category_stalls_cursor_only_twice(store: Store) -> None:
    search = {("019", 0): ["r3"], ("019", 1): ["r5"]}
    _known(store, "r3")
    cursors = []
    for _ in range(3):
        client = FakeClient(search=search, errors={"search:002": CookidooError("Cookidoo: błąd")})
        _list(CookidooSource(client, store))
        cursors.append(store.get_meta(CURSOR))
    assert cursors == [None, None, "1"]


def test_partial_list_error_survives_crawl(store: Store, tmp_path: Path) -> None:
    client = FakeClient(custom=["r1"], errors={"search:002": CookidooError("Cookidoo: strona nieudana")})
    result = _run(store, _settings(tmp_path), cookidoo_client=lambda: client)["cookidoo"]
    assert result.added == 1
    assert "strona nieudana" in (store.get_meta("last_crawl_error:cookidoo") or "")


def test_nothing_listed_reports_error_not_empty_sitemap(store: Store, tmp_path: Path) -> None:
    client = FakeClient(errors={"managed": CookidooError("Cookidoo: strona nieudana")})
    result = _run(store, _settings(tmp_path), cookidoo_client=lambda: client)["cookidoo"]
    error = store.get_meta("last_crawl_error:cookidoo") or ""
    assert result.errors == 1 and "strona nieudana" in error and "sitemapa" not in error
    assert store.get_meta("last_crawl_at:cookidoo") is None


def test_abort_during_search_still_propagates(store: Store) -> None:
    client = FakeClient(custom=["r1"], errors={"search:002": CookidooAbort("Cookidoo: przerwano")})
    with pytest.raises(CookidooAbort):
        CookidooSource(client, store).list_urls(fetch=lambda url: "")


# --- celowane wyszukiwanie po częstych składnikach ---------------------------------------------------


def _bought(store: Store, *names: str) -> None:
    """Składniki od najczęściej do najrzadziej kupowanego."""
    purchases = []
    for index, name in enumerate(names):
        days = tuple(TODAY - timedelta(days=d) for d in range(len(names) - index))
        code = f"n:{index}"
        purchases.append(Purchase(code, "lidl", name, (name,), len(days), 1.0, days[-1], TODAY, days, "food"))
        store.set_mapping(code, "approved", name, None, name)
    store.replace_purchases(purchases)


def _targeted(store: Store, client: FakeClient) -> list[str]:
    return _list(CookidooSource(client, store, today=TODAY))


def test_targeted_alternate_with_unknown_then_known(store: Store) -> None:
    _bought(store, "składnik a", "składnik b")
    client = FakeClient(
        custom=["r1", "r2"],
        managed=["r10", "r11", "r12"],
        search={("019", 0): ["r20", "r21", "r13"]},
        queries={("składnik a", 0): ["r30", "r31", "r1"], ("składnik b", 0): ["r40", "r30", "r10", "x1"]},
    )
    _known(store, "r10")
    store.set_meta(f"crawl_skip:cookidoo:{BASE}r11", TODAY.isoformat())
    # celowane (nieznane, przeplot po składnikach): r30, r40, r31; pozostałe nieznane: r20, r21, r12, r13
    expected = ["r1", "r2", "r30", "r20", "r40", "r21", "r31", "r12", "r13", "r10", "r11"]
    assert _targeted(store, client) == expected
    assert client.searched == [("składnik a", 0, "4,5"), ("składnik b", 0, "4,5")]


def test_expired_skip_keeps_its_place_when_targeted(store: Store) -> None:
    _bought(store, "składnik a")
    store.set_meta(f"crawl_skip:cookidoo:{BASE}r10", (TODAY - timedelta(days=31)).isoformat())
    store.set_meta(f"crawl_skip:cookidoo:{BASE}r11", TODAY.isoformat())
    client = FakeClient(managed=["r10", "r11", "r12"], queries={("składnik a", 0): ["r30"]})
    assert _targeted(store, client) == ["r30", "r10", "r12", "r11"]


def test_targeted_share_half_of_daily_limit(store: Store, tmp_path: Path) -> None:
    _bought(store, "składnik a")
    for rid in ("r10", "r11"):
        _known(store, rid)
    client = FakeClient(
        managed=["r10", "r11", "r12", "r13", "r14"],
        queries={("składnik a", 0): ["r30", "r31", "r32"]},
    )
    settings = _settings(tmp_path, cookidoo_daily_limit=4)
    result = _run(store, settings, cookidoo_client=lambda: client)["cookidoo"]
    assert client.fetched == ["r30", "r12", "r31", "r13"]
    assert (result.added, result.limit_reached) == (4, True)


def test_custom_collections_stay_first_under_limit(store: Store, tmp_path: Path) -> None:
    _bought(store, "składnik a")
    client = FakeClient(
        custom=["r1", "r2"],
        managed=["r2", "r12", "r13"],
        queries={("składnik a", 0): ["r1", "r30", "r31"]},
    )
    settings = _settings(tmp_path, cookidoo_daily_limit=4)
    _run(store, settings, cookidoo_client=lambda: client)
    assert client.fetched == ["r1", "r2", "r30", "r12"]


@pytest.mark.parametrize(
    ("targeted", "expected"),
    [
        ([], ["r12", "r13", "r14", "r15"]),
        (["r30"], ["r30", "r12", "r13", "r14"]),
    ],
)
def test_other_side_fills_limit_when_targeted_run_out(
    store: Store, tmp_path: Path, targeted: list[str], expected: list[str]
) -> None:
    _bought(store, "składnik a")
    client = FakeClient(managed=["r12", "r13", "r14", "r15"], queries={("składnik a", 0): targeted})
    _run(store, _settings(tmp_path, cookidoo_daily_limit=4), cookidoo_client=lambda: client)
    assert client.fetched == expected


def test_targeted_fill_limit_when_rest_runs_out(store: Store, tmp_path: Path) -> None:
    _bought(store, "składnik a")
    client = FakeClient(managed=["r12"], queries={("składnik a", 0): ["r30", "r31", "r32", "r33"]})
    _run(store, _settings(tmp_path, cookidoo_daily_limit=4), cookidoo_client=lambda: client)
    assert client.fetched == ["r30", "r12", "r31", "r32"]


def test_all_targeted_known_keeps_previous_order(store: Store) -> None:
    _bought(store, "składnik a")
    for rid in ("r10", "r30"):
        _known(store, rid)
    client = FakeClient(
        custom=["r1"], managed=["r10", "r12"], queries={("składnik a", p): ["r30", "r1"] for p in range(9)}
    )
    assert _targeted(store, client) == ["r1", "r10", "r12"]


def test_targeted_reads_next_level_only_when_level_is_known(store: Store) -> None:
    _bought(store, "składnik a", "składnik b")
    _known(store, "r30")
    client = FakeClient(
        queries={("składnik a", 0): ["r30"], ("składnik a", 1): ["r31"], ("składnik a", 2): ["r32"]}
    )
    assert _targeted(store, client) == ["r31"]
    assert [(q, p) for q, p, _ in client.searched] == [
        ("składnik a", 0),
        ("składnik b", 0),
        ("składnik a", 1),  # „składnik b” dał pustą stronę, nie jest pytany dalej
    ]
    assert store.get_meta(CURSOR) == "0"  # celowane nie mają kursora i nie ruszają kursora kategorii


def test_targeted_stops_after_first_failed_query(store: Store) -> None:
    _bought(store, "składnik a", "składnik b", "składnik c")
    client = FakeClient(
        queries={("składnik a", 0): ["r30"], ("składnik c", 0): ["r31"]},
        errors={"query:składnik b": CookidooError("Cookidoo: błąd")},
    )
    assert _targeted(store, client) == ["r30"]  # zebrane przed błędem zostaje
    assert [(q, p) for q, p, _ in client.searched] == [("składnik a", 0), ("składnik b", 0)]


def test_targeted_does_not_read_next_level_after_error(store: Store) -> None:
    _bought(store, "składnik a", "składnik b")
    _known(store, "r30")
    client = FakeClient(
        custom=["r1"],
        queries={("składnik a", 0): ["r30"], ("składnik a", 1): ["r31"]},
        errors={"query:składnik b": CookidooError("Cookidoo: błąd")},
    )
    assert _targeted(store, client) == ["r1"]
    assert [(q, p) for q, p, _ in client.searched] == [("składnik a", 0), ("składnik b", 0)]


def test_targeted_drops_empty_ingredient(store: Store) -> None:
    _bought(store, "składnik a", "składnik b")
    _known(store, "r30")
    client = FakeClient(queries={("składnik b", 0): ["r30"], ("składnik b", 1): ["r31"]})
    assert _targeted(store, client) == ["r31"]
    assert [(q, p) for q, p, _ in client.searched] == [
        ("składnik a", 0),  # pusto: odpada
        ("składnik b", 0),
        ("składnik b", 1),
    ]


def test_targeted_reads_at_most_max_levels(store: Store) -> None:
    _bought(store, "składnik a")
    client = FakeClient(custom=["r1"], queries={("składnik a", p): [f"r3{p}"] for p in range(9)})
    for p in range(9):
        _known(store, f"r3{p}")
    assert _targeted(store, client) == ["r1"]
    assert [p for _, p, _ in client.searched] == list(range(MAX_LEVELS))


def test_targeted_empty_level_ends_search(store: Store) -> None:
    _bought(store, "składnik a")
    client = FakeClient(custom=["r1"])
    assert _targeted(store, client) == ["r1"]
    assert [p for _, p, _ in client.searched] == [0]


def test_targeted_search_error_keeps_rest(store: Store) -> None:
    _bought(store, "składnik a", "składnik b")
    client = FakeClient(
        managed=["r12"],
        queries={("składnik a", 0): ["r40"]},
        errors={"query:składnik b": CookidooError("Cookidoo: fraza nieudana")},
    )
    assert _targeted(store, client) == ["r40", "r12"]
    error = store.get_meta("last_crawl_error:cookidoo") or ""
    assert "wyszukiwanie po składnikach" in error and "fraza nieudana" in error


def test_targeted_error_is_visible_after_earlier_errors(store: Store) -> None:
    _bought(store, "składnik a")
    client = FakeClient(
        custom=["r1"],
        errors={
            "managed_page": CookidooError("Cookidoo: strona nieudana " + "x" * 300),
            "query:składnik a": CookidooError("Cookidoo: fraza nieudana"),
        },
    )
    assert _targeted(store, client) == ["r1"]
    error = store.get_meta("last_crawl_error:cookidoo") or ""
    assert "nieudane zapytania: 2" in error and "wyszukiwanie po składnikach" in error


def test_all_targeted_failed_keeps_previous_order(store: Store) -> None:
    _bought(store, "składnik a")
    _known(store, "r10")
    client = FakeClient(
        managed=["r10", "r12"], errors={"query:składnik a": CookidooError("Cookidoo: fraza nieudana")}
    )
    assert _targeted(store, client) == ["r10", "r12"]
    assert "fraza nieudana" in (store.get_meta("last_crawl_error:cookidoo") or "")


def test_login_block_during_targeted_search_propagates(store: Store) -> None:
    _bought(store, "składnik a")
    client = FakeClient(custom=["r1"], errors={"query:składnik a": CookidooLoginBlocked("Cookidoo: blokada")})
    with pytest.raises(CookidooLoginBlocked):
        _targeted(store, client)


def test_abort_during_targeted_search_keeps_collected_lists(store: Store) -> None:
    _bought(store, "składnik a", "składnik b")
    client = FakeClient(
        custom=["r1"],
        managed=["r10"],
        search={("019", 0): ["r20"]},
        errors={"query:składnik a": CookidooAbort("Cookidoo: przerwano")},
    )
    assert _targeted(store, client) == ["r1", "r10", "r20"]
    assert [q for q, _, _ in client.searched] == ["składnik a"]
    error = store.get_meta("last_crawl_error:cookidoo") or ""
    assert "wyszukiwanie po składnikach" in error and "przerwano" in error


def test_without_purchases_no_search(store: Store) -> None:
    _known(store, "r10")
    client = FakeClient(custom=["r1"], managed=["r10", "r12"])
    assert _targeted(store, client) == ["r1", "r10", "r12"]
    assert client.searched == []


# --- potok ------------------------------------------------------------------------------------------


def _run(store: Store, settings: Settings, **kwargs: Any) -> dict[str, CrawlResult]:
    def fetch(url: str) -> str:
        raise RuntimeError("offline")

    return run_catalog(
        store, settings, fetch=fetch, ask_ingredients=None, ask_meta=None, today=TODAY, **kwargs
    )


def _settings(tmp_path: Path, **over: Any) -> Settings:
    base: dict[str, Any] = {"data_dir": tmp_path, "log_level": "info", "dev": True, "sources": ("cookidoo",)}
    return Settings(**{**base, **over})


@pytest.mark.parametrize(("over", "limit"), [({}, 40), ({"cookidoo_daily_limit": 3}, 3)])
def test_run_catalog_uses_cookidoo_limit_and_closes_client(
    store: Store, tmp_path: Path, over: dict[str, Any], limit: int
) -> None:
    client = FakeClient(custom=[f"r{i}" for i in range(45)])
    settings = _settings(tmp_path, crawl_daily_limit=2, **over)
    result = _run(store, settings, cookidoo_client=lambda: client)["cookidoo"]
    assert (result.added, result.limit_reached, client.closed) == (limit, True, 1)
    assert store.recipe_count("cookidoo") == limit


def test_run_catalog_without_login_is_silent(store: Store, tmp_path: Path) -> None:
    assert _run(store, _settings(tmp_path)) == {}
    assert _run(store, _settings(tmp_path), source="cookidoo") == {}
    assert store.meta_keys("last_crawl") == set()


def test_abort_returns_request_to_daily_counter(store: Store, tmp_path: Path) -> None:
    client = FakeClient(
        custom=["r1", "r2", "r3", "r4"],
        errors={"r2": CookidooError("Cookidoo: błąd"), "r3": CookidooAbort("Cookidoo: przerwano")},
    )
    result = _run(store, _settings(tmp_path), cookidoo_client=lambda: client)["cookidoo"]
    assert client.fetched == ["r1", "r2", "r3"]
    assert (result.added, result.errors) == (1, 2)
    assert store.get_meta("crawl_used:cookidoo") == f"{TODAY.isoformat()}:2"
    assert "przerwano" in (store.get_meta("last_crawl_error:cookidoo") or "")
    assert store.meta_keys("crawl_skip:cookidoo:") == set()


def test_abort_while_listing_is_recorded(store: Store, tmp_path: Path) -> None:
    client = FakeClient(errors={"list": CookidooAbort("Cookidoo: logowanie nieudane")})
    result = _run(store, _settings(tmp_path), cookidoo_client=lambda: client)["cookidoo"]
    assert (result.errors, client.closed) == (1, 1)
    assert "logowanie nieudane" in (store.get_meta("last_crawl_error:cookidoo") or "")


def test_cookidoo_crash_does_not_stop_pipeline(
    store: Store, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> FakeClient:
        raise RuntimeError("SENTINEL")

    results = _run(store, _settings(tmp_path, sources=("cookidoo", "lidl")), cookidoo_client=broken)
    assert list(results) == ["lidl"]
    assert "RuntimeError" in (store.get_meta("last_crawl_error:cookidoo") or "")
    assert "SENTINEL" not in caplog.text + (store.get_meta("last_crawl_error:cookidoo") or "")


@pytest.mark.parametrize("configured", [True, False])
def test_default_runner_passes_factory_and_clears_block(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    store.save_cookidoo_account(
        CookidooAccount("osoba@example.org", None, "auth_error", "x", TODAY.isoformat())
    )
    seen: dict[str, Any] = {}

    def fake_run(store_: Store, settings: Settings, **kwargs: Any) -> dict[str, CrawlResult]:
        seen.update(kwargs)
        return {}

    monkeypatch.setattr(pipeline, "run_catalog", fake_run)
    over: dict[str, Any] = (
        {"cookidoo_email": "osoba@example.org", "cookidoo_password": "haslo"} if configured else {}
    )
    runner = default_crawl_runner(_settings(tmp_path, **over), store)
    account = store.cookidoo_account()
    if configured:
        assert account is not None and account.blocked_day is None
    else:
        assert account is None  # login usunięty z opcji: token nie zostaje w bazie
    runner(None)
    if configured:
        with seen["cookidoo_client"]() as client:  # leniwy: bez zapytania nie ma sieci
            assert client is not None
    else:
        assert seen["cookidoo_client"] is None
