"""Własne posiłki: składniki, wartości i walidacja wpisu (bez HTTP i bez sieci)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from dieta.estimate import NutritionSeed, load_nutrition_seed
from dieta.nutrition_lookup import NutritionValue, fill_ingredient_nutrition
from dieta.own_meals import (
    LineInput,
    Submitted,
    Values,
    check_line,
    check_previews,
    check_values,
    line_totals,
    parse_number,
    ready_to_save,
    resolve,
    sum_totals,
)
from dieta.store import Store


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


@pytest.fixture
def seed() -> NutritionSeed:
    return load_nutrition_seed()


def _table_only(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
    found: dict[int, NutritionValue] = {}
    fill_ingredient_nutrition(items, seed, None, None, found.__setitem__)
    return found


def _forbidden(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
    raise AssertionError(f"lookup nie powinien być wołany: {items}")


def test_parse_number_accepts_comma_and_rejects_garbage() -> None:
    assert parse_number("1,5") == 1.5
    assert parse_number(" 10 ") == 10.0
    assert parse_number("abc") is None
    assert parse_number("nan") is None
    assert parse_number("inf") is None


def test_check_line_limits() -> None:
    assert check_line("jajko", 3, "szt") is None
    assert check_line("jajko", 0, "szt") is not None
    assert check_line("jajko", 5001, "g") is not None
    assert check_line("jajko", 3, "ml") is not None
    assert check_line("x" * 81, 1, "g") is not None
    assert check_line("   ", 1, "g") is not None


def test_check_values_limits() -> None:
    ok = {"kcal": 143.0, "protein": 12.5, "carbs": 0.7, "fat": 9.5, "piece_g": 60.0}
    assert check_values(**ok) is None
    assert check_values(**{**ok, "kcal": 901.0}) is not None
    assert check_values(**{**ok, "protein": 101.0}) is not None
    assert check_values(**{**ok, "piece_g": 0.0}) is not None
    assert check_values(**{**ok, "piece_g": 2001.0}) is not None


def test_resolve_prefers_db_row_and_never_calls_lookup(store: Store, seed: NutritionSeed) -> None:
    ing = store.upsert_ingredient("jajko", None)
    store.save_ingredient_nutrition(
        ing,
        kcal=143.0,
        protein=12.5,
        carbs=0.7,
        fat=None,
        piece_g=60.0,
        source="table",
        confidence="high",
        status="approved",
    )
    [p] = resolve(store, seed, [LineInput("Jajko", 3, "szt")], _forbidden)
    assert (p.origin, p.name, p.in_db) == ("db", "jajko", True)
    assert ing in store.ingredient_names()
    assert p.values == Values(143.0, 12.5, 0.7, 0.0, 60.0)  # makro None liczy się jak 0


def test_resolve_unknown_uses_lookup_and_writes_nothing(store: Store, seed: NutritionSeed) -> None:
    def fake(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
        return {
            key: NutritionValue(
                kcal=250.0,
                protein=5.0,
                carbs=30.0,
                fat=12.0,
                piece_g=None,
                source="off",
                confidence="high",
                status="auto",
            )
            for key, _name in items
        }

    [p] = resolve(store, seed, [LineInput("płatki owsiane błyskawiczne", 50, "g")], fake)
    assert (p.origin, p.values.kcal, p.source) == ("lookup", 250.0, "off")
    assert store.ingredient_nutrition() == {} and store.ingredient_names() == {}
    assert not ready_to_save([p])  # automat trzeba najpierw pokazać


def test_three_eggs_and_butter_scenario(store: Store, seed: NutritionSeed) -> None:
    lines = [LineInput("jajko", 3, "szt"), LineInput("masło", 10, "g")]
    previews = resolve(store, seed, lines, _table_only)
    totals = sum_totals(previews)
    egg = seed.find("jajko")
    butter = seed.find("masło")
    assert egg is not None and butter is not None
    expected_kcal = egg[1].kcal * (3 * (egg[1].piece_g or 0)) / 100 + butter[1].kcal * 10 / 100
    assert totals.kcal == pytest.approx(expected_kcal)
    assert [p.name for p in previews] == ["jajka", "masło"]


def test_existing_ingredient_without_values_keeps_its_name(store: Store, seed: NutritionSeed) -> None:
    store.upsert_ingredient("jajko", None)
    [p] = resolve(store, seed, [LineInput("Jajko", 1, "szt")], _table_only)
    assert (p.name, p.origin) == ("jajko", "lookup")


def test_submitted_values_skip_lookup_only_for_the_same_name(store: Store, seed: NutritionSeed) -> None:
    shown = Values(100.0, 1.0, 2.0, 3.0, None)
    sub = Submitted("xyzzy", shown, shown, "off", "high")
    [p] = resolve(store, seed, [LineInput("Xyzzy", 100, "g", sub)], _forbidden)
    assert (p.origin, p.changed, p.values) == ("form", False, shown)
    [renamed] = resolve(store, seed, [LineInput("plugh", 100, "g", sub)], _table_only)
    assert renamed.origin == "none"


def test_correction_applies_to_both_rows_of_the_same_ingredient(store: Store, seed: NutritionSeed) -> None:
    shown = Values(100.0, 1.0, 2.0, 3.0, None)
    fixed = Submitted("xyzzy", Values(200.0, 1.0, 2.0, 3.0, None), shown, "off", "high")
    same = Submitted("xyzzy", shown, shown, "off", "high")
    lines = [LineInput("xyzzy", 100, "g", same), LineInput("xyzzy", 100, "g", fixed)]
    previews = resolve(store, seed, lines, _forbidden)
    assert sum_totals(previews).kcal == pytest.approx(400.0)


def test_corrections_of_different_fields_merge_and_same_field_conflicts(
    store: Store, seed: NutritionSeed
) -> None:
    shown = Values(100.0, 1.0, 2.0, 3.0, None)

    def line(unit: str, values: Values) -> LineInput:
        return LineInput("xyzzy", 1, unit, Submitted("xyzzy", values, shown, "off", "high"))

    # wiersz w g nie ma pola wagi sztuki: sama waga z drugiego wiersza nie jest konfliktem
    lines = [line("g", Values(150.0, 1.0, 2.0, 3.0, None)), line("szt", Values(150.0, 1.0, 2.0, 3.0, 50.0))]
    previews = resolve(store, seed, lines, _forbidden)
    assert check_previews(previews) is None
    assert {p.values for p in previews} == {Values(150.0, 1.0, 2.0, 3.0, 50.0)}

    lines = [line("g", Values(150.0, 1.0, 2.0, 3.0, None)), line("g", Values(160.0, 1.0, 2.0, 3.0, None))]
    assert check_previews(resolve(store, seed, lines, _forbidden)) is not None


def test_unknown_without_value_blocks_save(store: Store, seed: NutritionSeed) -> None:
    previews = resolve(store, seed, [LineInput("xyzzy niewiadoma", 100, "g")], _table_only)
    assert line_totals(previews[0]) is None
    assert not ready_to_save(previews)


def test_szt_without_piece_g_blocks_save(store: Store, seed: NutritionSeed) -> None:
    previews = resolve(store, seed, [LineInput("xyzzy niewiadoma", 2, "szt")], _table_only)
    assert not ready_to_save(previews)


def test_totals_sum_over_lines(store: Store, seed: NutritionSeed) -> None:
    ing = store.upsert_ingredient("ser", None)
    store.save_ingredient_nutrition(
        ing,
        kcal=100.0,
        protein=10.0,
        carbs=1.0,
        fat=5.0,
        piece_g=None,
        source="manual",
        confidence="high",
        status="approved",
    )
    previews = resolve(store, seed, [LineInput("ser", 200, "g")], _table_only)
    totals = sum_totals(previews)
    assert totals.kcal == pytest.approx(200.0)
    assert totals.protein == pytest.approx(20.0)
