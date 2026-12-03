import dataclasses
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from dieta.store import _MIGRATIONS, EntryItem, MealLogEntry, NutritionWrite, SnackEntry, SnackNotFound, Store


def _entry(
    day: date = date(2026, 11, 23), person: int = 1, slot: str = "lunch", **kw: object
) -> MealLogEntry:
    fields: dict[str, object] = {
        "status": "eaten",
        "recipe_id": 3,
        "title": "Zupa",
        "portions": 1.5,
        "kcal": 500.0,
        "protein": 30.0,
        "fat": 10.0,
        "carbs": 60.0,
    }
    fields.update(kw)
    return MealLogEntry(day, person, slot, **fields)  # type: ignore[arg-type]


def test_migration_v5_to_v6_keeps_data_and_adds_meal_log(tmp_path: Path) -> None:
    path = tmp_path / "v5.db"
    conn = sqlite3.connect(path)
    for version, script in enumerate(_MIGRATIONS[:5], start=1):
        conn.executescript(f"BEGIN;{script}PRAGMA user_version = {version};COMMIT;")
    conn.execute("INSERT INTO weight (person_id, day, kg) VALUES (1, '2026-11-01', 80)")
    conn.execute(
        "INSERT INTO plan (week_start, status, seed, params_json, created_at) "
        "VALUES ('2026-11-23', 'draft', 1, '{}', 'x')"
    )
    conn.commit()
    conn.close()
    assert len(_MIGRATIONS) == 16

    store = Store(path)

    check = sqlite3.connect(path)
    assert check.execute("PRAGMA user_version").fetchone()[0] == 16
    assert check.execute("SELECT COUNT(*) FROM meal_log").fetchone()[0] == 0
    assert check.execute("SELECT COUNT(*) FROM plan").fetchone()[0] == 1
    assert store.latest_weight(1) == 80.0


def test_set_and_read_entry(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.set_meal_log(_entry())
    assert store.meal_log(date(2026, 11, 23), date(2026, 11, 23)) == [_entry()]


def test_same_key_overwrites_state(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.set_meal_log(_entry())
    store.set_meal_log(_entry(status="skipped", kcal=0.0, protein=None, fat=None, carbs=None))
    rows = store.meal_log(date(2026, 11, 23), date(2026, 11, 23))
    assert len(rows) == 1
    assert rows[0].status == "skipped"
    assert rows[0].kcal == 0.0


def test_clear_removes_row_and_missing_is_noop(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.set_meal_log(_entry())
    store.clear_meal_log(date(2026, 11, 23), 1, "lunch")
    store.clear_meal_log(date(2026, 11, 23), 1, "lunch")
    assert store.meal_log(date(2026, 11, 1), date(2026, 11, 30)) == []


def test_range_is_inclusive_and_sorted(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.set_meal_log(_entry(date(2026, 11, 25)))
    store.set_meal_log(_entry(date(2026, 11, 23), person=2))
    store.set_meal_log(_entry(date(2026, 11, 23), person=1))
    store.set_meal_log(_entry(date(2026, 11, 26)))
    rows = store.meal_log(date(2026, 11, 23), date(2026, 11, 25))
    assert [(r.day.day, r.person_id) for r in rows] == [(23, 1), (23, 2), (25, 1)]


def test_invalid_person_rejected(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    with pytest.raises(ValueError):
        store.set_meal_log(_entry(person=3))


def test_check_constraints(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    with pytest.raises(sqlite3.IntegrityError):
        store.set_meal_log(_entry(status="bogus"))
    with pytest.raises(sqlite3.IntegrityError):
        store.set_meal_log(_entry(slot="brunch"))


def _add_items(path: Path, slot: str) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT OR IGNORE INTO ingredient (id, name) VALUES (1, 'jajko')")
        conn.execute(
            "INSERT INTO meal_log_item (day, person_id, slot, pos, ingredient_id, amount, unit, grams) "
            "VALUES ('2026-11-23', 1, ?, 0, 1, 3, 'szt', 150)",
            (slot,),
        )


def _item_slots(path: Path) -> list[str]:
    with sqlite3.connect(path) as conn:
        return [r[0] for r in conn.execute("SELECT slot FROM meal_log_item ORDER BY slot")]


def test_overwrite_and_clear_drop_meal_log_items_of_that_row_only(tmp_path: Path) -> None:
    path = tmp_path / "d.db"
    store = Store(path)
    day = date(2026, 11, 23)
    entry = MealLogEntry(day, 1, "lunch", "substitute", None, "Jajka", None, 200.0, None, None, None)
    store.set_meal_log(entry)
    store.set_meal_log(dataclasses.replace(entry, slot="dinner"))
    _add_items(path, "lunch")
    _add_items(path, "dinner")

    store.set_meal_log(dataclasses.replace(entry, title="Owsianka"))
    assert _item_slots(path) == ["dinner"]

    store.clear_meal_log(day, 1, "dinner")
    assert _item_slots(path) == []


DAY = date(2026, 11, 23)


def _own(person: int = 1) -> MealLogEntry:
    return MealLogEntry(DAY, person, "lunch", "substitute", None, "jajka", None, 200.0, 1.0, 2.0, 3.0)


def test_save_entries_overwrites_items_and_creates_ingredients(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    butter = EntryItem("masło", 10, "g", 10)
    value = NutritionWrite("jajka", 143, 12.6, 0.7, 9.5, 55, "table", "high", "auto")
    store.save_entries([(_own(), [EntryItem("jajka", 3, "szt", 165), butter])], [], [value])
    assert store.meal_log_items(DAY, 1, "lunch") == [EntryItem("jajka", 3, "szt", 165), butter]
    assert [r.name for r in store.ingredient_nutrition().values()] == ["jajka"]
    assert store.meal_log_item_keys(DAY) == {(1, "lunch")}

    store.save_entries([(_own(), [butter])], [])
    assert store.meal_log_items(DAY, 1, "lunch") == [butter]


def test_save_entries_is_one_transaction(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    item = EntryItem("masło", 10, "g", 10)
    value = NutritionWrite("masło", 740, 0.7, 0.6, 82, None, "table", "high", "auto")
    foreign = SnackEntry(999, DAY, 1, "masło", 74.0, None, None, None)
    with pytest.raises(SnackNotFound):
        store.save_entries([(_own(), [item])], [(foreign, [item])], [value])
    assert store.meal_log(DAY, DAY) == []
    assert store.ingredient_names() == {} and store.ingredient_nutrition() == {}


def test_snack_edit_and_delete_check_owner(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    item = EntryItem("masło", 10, "g", 10)
    new = SnackEntry(None, DAY, 1, "masło", 74.0, 0.1, 8.2, 0.1)
    store.save_entries([], [(new, [item]), (new, [item])])
    first, second = store.snacks(DAY, DAY)
    edited = dataclasses.replace(first, title="inne", kcal=10.0)
    store.save_entries([], [(edited, [EntryItem("ryż", 5, "g", 5)])])
    assert store.snacks(DAY, DAY) == [edited, second]
    assert [i.name for i in store.snack_items(edited.id or 0)] == ["ryż"]
    assert not store.delete_snack(edited.id or 0, DAY, 2)
    assert not store.delete_snack(edited.id or 0, date(2026, 11, 24), 1)
    assert store.delete_snack(edited.id or 0, DAY, 1)
    assert store.snacks(DAY, DAY) == [second]
    assert store.snack_items(edited.id or 0) == []
