"""Pamięć odczytów mappings/purchases/catalog_items: unieważniana tylko zapisami w ich tabelach."""

from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from dieta.sources.base import Recipe
from dieta.store import NewPlanMeal, NewPlanSession, RecipeMeta, Store
from dieta.zakupy_client import CatalogItem, Purchase

READS = ("mappings", "purchases", "catalog_items")
WEEK = date(2026, 11, 23)


def _purchase(code: str, name: str = "Produkt") -> Purchase:
    day = date(2026, 11, 20)
    return Purchase(code, "sklep", name, (name,), 1, 2.5, day, day, (day,), "x")


def _item(ean: str, price: float = 3.0) -> CatalogItem:
    return CatalogItem(ean, "Produkt", None, 500.0, "g", price, "2026-11-20")


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "d.db")
    store.replace_purchases([_purchase("k1")], "2026-11-20T00:00:00")
    store.set_mapping("k1", "approved", "ryż", "dry", "Produkt")
    store.upsert_catalog_items([_item("e1")], "2026-11-20T00:00:00")
    return store


def _connections(store: Store, monkeypatch: pytest.MonkeyPatch, call: Callable[[], object]) -> int:
    opened: list[int] = []
    real = store._connect
    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", lambda: opened.append(1) or real())
        call()
    return len(opened)


def _read_all(store: Store) -> None:
    for name in READS:
        getattr(store, name)()


def test_repeated_read_does_not_query_and_survives_caller_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    first = {name: getattr(store, name)() for name in READS}
    assert all(first.values())
    for name in READS:
        got = getattr(store, name)()
        assert got == first[name]
        got.clear()
        assert getattr(store, name)() == first[name]
    assert _connections(store, monkeypatch, lambda: _read_all(store)) == 0


def _heart(store: Store) -> None:
    store.set_flag(1, "liked", True)


def _plan(store: Store) -> None:
    recipe = Recipe(
        source="respo", source_id="r", title="R", url="https://example.org/r", image=None, servings=2,
        kcal=400.0, protein=25, carbs=40, fat=12, minutes=30, tags=(), category_hint=None, ingredients=(),
    )  # fmt: skip
    rid = store.upsert_recipe(recipe, RecipeMeta("lunch", 3, True, "rule"))
    sessions, meals = [NewPlanSession("lunch", rid, 0, 1)], [NewPlanMeal(0, "lunch", 0, 1.0, 1.0)]
    plan_id = store.save_plan(WEEK, "draft", 1, "{}", sessions, meals)
    store.save_undo(plan_id, "{}")
    store.replace_plan_contents(plan_id, sessions, meals)
    store.set_plan_status(plan_id, "approved")


@pytest.mark.parametrize("write", [_heart, _plan, lambda s: s.set_meta("probe", "1")])
def test_unrelated_write_keeps_cached_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: Callable[[Store], None]
) -> None:
    store = _store(tmp_path)
    _read_all(store)
    before = store.data_version
    write(store)
    assert store.data_version > before
    assert _connections(store, monkeypatch, lambda: _read_all(store)) == 0


def _sql(statement: str) -> Callable[[Store], None]:
    def run(store: Store) -> None:
        with closing(store._connect()) as conn, conn:
            conn.execute(statement)

    return run


@pytest.mark.parametrize(
    ("write", "stale"),
    [
        (lambda s: s.replace_purchases([_purchase("k1", "Nowa")], "t"), {"mappings", "purchases"}),
        (_sql("DELETE FROM purchase"), {"mappings", "purchases"}),
        (lambda s: s.set_mapping("k1", "excluded", None, None, "Produkt"), {"mappings"}),
        (_sql("DELETE FROM mapping"), {"mappings"}),
        (lambda s: s.upsert_ingredient("ryż", "fresh"), {"mappings"}),
        (_sql("UPDATE ingredient SET name = 'kasza'"), {"mappings"}),
        (lambda s: s.upsert_catalog_items([_item("e1", 9.0)], "t"), {"catalog_items"}),
        (lambda s: s.upsert_catalog_items([_item("e2")], "t"), {"catalog_items"}),
        (_sql("DELETE FROM catalog_item"), {"catalog_items"}),
    ],
)
def test_dependent_write_refreshes_only_affected_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: Callable[[Store], None], stale: set[str]
) -> None:
    store = _store(tmp_path)
    before = {name: getattr(store, name)() for name in READS}
    write(store)
    for name in READS:
        got: list[object] = []
        read = getattr(store, name)
        opened = _connections(store, monkeypatch, lambda r=read, out=got: out.extend(r()))
        assert opened == (1 if name in stale else 0), name
        assert got == getattr(Store(tmp_path / "d.db"), name)(), name
        assert (got != before[name]) == (name in stale), name


def test_write_through_other_store_instance_invalidates(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert len(store.purchases()) == 1
    Store(tmp_path / "d.db").replace_purchases([_purchase("k1"), _purchase("k2")], "t")
    assert len(store.purchases()) == 2
