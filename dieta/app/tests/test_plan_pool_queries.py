"""Pula i widok planu: zapytania wsadowe zamiast zapytań per przepis, bez zmiany wyników."""

import dataclasses
from datetime import date
from pathlib import Path

import pytest

from dieta import estimate, shopping
from dieta import plan_service as svc
from dieta.match import DEFAULT_BASICS
from dieta.profile import IngredientStat
from dieta.settings import Settings
from dieta.sources.base import RawIngredient, Recipe
from dieta.store import NewPlanMeal, NewPlanSession, Profile, RecipeMeta, Store

WEEK = date(2026, 11, 23)


def _add(
    store: Store,
    title: str,
    category: str,
    ingredients: tuple[tuple[str, float | None], ...],
    kcal: float | None = 400.0,
) -> int:
    recipe = Recipe(
        source="respo",
        source_id=title,
        title=title,
        url=f"https://example.org/{title}",
        image=None,
        servings=2,
        kcal=kcal,
        protein=None if kcal is None else 25,
        carbs=None if kcal is None else 40,
        fat=None if kcal is None else 12,
        minutes=30,
        tags=(),
        category_hint=None,
        ingredients=tuple(RawIngredient(n, a, None if a is None else "g", n) for n, a in ingredients),
    )
    return store.upsert_recipe(recipe, RecipeMeta(category, 3, True, "rule"))


def _estimate(store: Store, recipe_id: int, kcal: float) -> None:
    assert store.save_recipe_estimate(
        recipe_id,
        kcal=kcal,
        protein=20,
        carbs=30,
        fat=10,
        servings_estimated=False,
        coverage=0.9,
        status="auto",
        unknown=(),
        assumed=0,
    )


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, Settings, dict[str, int]]:
    assert "sól" in DEFAULT_BASICS
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    store = Store(settings.db_path)
    for pid in (1, 2):
        store.save_profile(
            Profile(pid, "f", date(date.today().year - 30, 1, 1), 165.0, 2, "maintain", 0.0, None, None, 0.3)
        )
        store.add_weight(pid, date(2026, 11, 1), 70.0)
    ids = {
        "A": _add(store, "A", "lunch", (("sól", 2), ("ryż", 300), ("kurczak", 100))),
        "B": _add(store, "B", "lunch", (("nieznany", None), ("kurczak", None), ("ryż", None))),
        "C": _add(store, "C", "dinner", ()),
        "D": _add(store, "D", "dinner", (("kurczak", 100),), kcal=None),
        "E": _add(store, "E", "snack", (("ryż", 50),), kcal=None),
    }
    _estimate(store, ids["D"], 350.0)
    _estimate(store, ids["E"], 200.0)
    store.set_flag(ids["E"], "dismissed", True)
    for name in ("sól", "ryż", "kurczak"):
        store.link_recipe_ingredient(name, name, "dry")
    stats = [IngredientStat(n, 1, 1.0, date(2026, 11, 20), 1.0, n == "ryż", None) for n in ("ryż", "kurczak")]
    monkeypatch.setattr(svc, "_stat_map", lambda store, settings: {s.ingredient: s for s in stats})
    return store, settings, ids


def _grow(store: Store, count: int = 20) -> None:
    for i in range(count):
        _add(store, f"Z{i:02d}", "breakfast", (("ryż", 100), ("kurczak", 100)))


def _count_connections(store: Store, monkeypatch: pytest.MonkeyPatch, call) -> int:  # type: ignore[no-untyped-def]
    opened: list[int] = []
    real = store._connect
    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", lambda: opened.append(1) or real())
        call()
    return len(opened)


def test_ingredient_names_many_matches_single_lookups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, ids = _setup(tmp_path, monkeypatch)
    wanted = [*ids.values(), 999_999]
    got = store.recipe_ingredient_names_many(wanted)
    assert got == {rid: store.recipe_ingredient_names(rid) for rid in wanted}
    assert got[ids["C"]] == []
    assert [text for text, _ in got[ids["B"]]] == ["nieznany", "kurczak", "ryż"]
    assert store.recipe_ingredient_names_many([]) == {}


def test_recipe_lines_many_matches_single_lookups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, ids = _setup(tmp_path, monkeypatch)
    wanted = [*ids.values(), 999_999]
    assert store.recipe_lines_many(wanted) == {rid: store.recipe_lines(rid) for rid in wanted}


def test_recipes_by_ids_keeps_order_and_skips_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, ids = _setup(tmp_path, monkeypatch)
    wanted = [ids["C"], 999_999, ids["A"], ids["E"]]
    got = store.recipes_by_ids(wanted, {}, DEFAULT_BASICS)
    assert got == [store.recipe(ids[key], {}, DEFAULT_BASICS) for key in ("C", "A", "E")]
    assert got[1].familiarity.total > 0
    assert store.recipes_by_ids([], {}, DEFAULT_BASICS) == []


def test_ingredient_names_many_handles_more_ids_than_sqlite_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, ids = _setup(tmp_path, monkeypatch)
    got = store.recipe_ingredient_names_many(range(1, 40_001))
    assert len(got) == 40_000
    assert got[ids["A"]] == store.recipe_ingredient_names(ids["A"])


@pytest.mark.parametrize("cheaper", [False, True])
def test_pool_items_and_estimated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cheaper: bool) -> None:
    store, settings, ids = _setup(tmp_path, monkeypatch)
    settings = dataclasses.replace(settings, cheaper_mode=cheaper)

    def summary(pool: svc.Pool) -> list[tuple[str, str | None, float, bool]]:
        return [(c.title, c.main_ingredient, round(c.home_ratio, 4), c.dismissed) for c in pool.items]

    home = (lambda x: x) if cheaper else (lambda x: 0.0)
    base = [
        ("A", "ryż", home(0.75), False),
        ("D", "kurczak", 0.0, False),
        ("B", "kurczak", home(0.5), False),
        ("C", None, 0.0, False),
    ]
    pool = svc.build_pool(store, settings)
    assert summary(pool) == base
    assert pool.estimated == {ids["D"]}
    extra = svc.build_pool(store, settings, extra_ids=[ids["E"], ids["A"], 999_999])
    assert summary(extra) == [*base, ("E", "ryż", home(1.0), True)]
    assert extra.estimated == {ids["D"], ids["E"]}


@pytest.mark.parametrize("cheaper", [False, True])
def test_pool_query_count_does_not_grow_with_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cheaper: bool
) -> None:
    store, settings, _ = _setup(tmp_path, monkeypatch)
    settings = dataclasses.replace(settings, cheaper_mode=cheaper)

    def count() -> int:
        svc.build_pool(store, settings)  # rozgrzanie pamięci odczytów: oba pomiary w tym samym stanie
        return _count_connections(store, monkeypatch, lambda: svc.build_pool(store, settings))

    _grow(store, 1)
    small = count()
    _grow(store, 20)
    assert count() == small


@pytest.mark.parametrize("cheaper", [False, True])
def test_view_reads_only_plan_recipes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cheaper: bool) -> None:
    store, settings, ids = _setup(tmp_path, monkeypatch)
    settings = dataclasses.replace(settings, cheaper_mode=cheaper)
    sessions = [
        NewPlanSession("lunch", ids["A"], 0, 1),
        NewPlanSession("dinner", ids["D"], 0, 1),
        NewPlanSession("snack1", ids["E"], 0, 1),  # odrzucony po wstawieniu do planu
    ]
    meals = [NewPlanMeal(0, s.slot, i, 1.0, 1.5) for i, s in enumerate(sessions)]
    store.save_plan(WEEK, "draft", 1, "{}", sessions, meals)

    def no_pool(*args: object, **kwargs: object) -> svc.Pool:
        raise AssertionError("view nie buduje całej puli")

    monkeypatch.setattr(svc, "build_pool", no_pool)
    before = svc.view(store, settings, WEEK)
    got = [(m.title, m.recipe_id, m.kcal1, m.kcal2, m.estimated, m.minutes) for m in before.days[0].meals]
    assert got == [
        ("E", ids["E"], 200, 300, True, 30),  # II śniadanie przed obiadem (DISPLAY_SLOTS)
        ("A", ids["A"], 400, 600, False, 30),
        ("D", ids["D"], 350, 525, True, 30),
    ]
    p1 = before.days[0].people[0]
    assert p1 is not None and p1.kcal == 950
    assert all(not d.meals for d in before.days[1:])
    store.set_meta("probe", "1")  # zimny cache przed obu pomiarami
    small = _count_connections(store, monkeypatch, lambda: svc.view(store, settings, WEEK))
    _grow(store, 20)
    assert _count_connections(store, monkeypatch, lambda: svc.view(store, settings, WEEK)) == small
    assert svc.view(store, settings, WEEK) == before


def test_context_rebuild_after_write_does_not_search_seed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, ids = _setup(tmp_path, monkeypatch)
    for line in store.recipe_lines(ids["A"]):
        assert line.ingredient_id is not None
        store.save_ingredient_nutrition(
            line.ingredient_id,
            kcal=100,
            protein=1,
            carbs=1,
            fat=1,
            piece_g=None,
            source="manual",
            confidence="high",
            status="approved",
        )
    first = shopping.build_context(store, WEEK)
    store.set_meta("probe", "1")

    def no_search(key: str) -> None:
        raise AssertionError(f"ponowne przeszukiwanie seeda: {key}")

    monkeypatch.setattr(estimate, "_phrase_re", no_search)
    again = shopping.build_context(store, WEEK)
    assert again is not first
    assert again.per100 == first.per100
