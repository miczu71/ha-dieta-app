import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from dieta.store import _MIGRATIONS, ActivityDay, GarminAccount, Store

KEY_SENTINEL = "SENTINEL-API-KEY"
TOKEN_SENTINEL = "SENTINEL-TOKEN"


def _account(person_id: int = 1, **overrides: object) -> GarminAccount:
    base = GarminAccount(person_id, KEY_SENTINEL, TOKEN_SENTINEL, 1_800_000_000, "linked", None, None)
    return replace(base, **overrides)  # type: ignore[arg-type]


def _day(day: date, **overrides: object) -> ActivityDay:
    base = ActivityDay(day, 2400, 600, 1800, 9000, 45, True, "23:59", True, 1_800_000_000)
    return replace(base, **overrides)  # type: ignore[arg-type]


def test_migration_v14_to_v15_keeps_data_adds_tables_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "v14.db"
    conn = sqlite3.connect(path)
    for version, script in enumerate(_MIGRATIONS[:14], start=1):
        conn.executescript(f"BEGIN;{script}PRAGMA user_version = {version};COMMIT;")
    conn.execute("INSERT INTO weight (person_id, day, kg) VALUES (1, '2026-12-01', 80)")
    conn.commit()
    conn.close()

    store = Store(path)

    with sqlite3.connect(path) as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == len(_MIGRATIONS) == 17
        tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"garmin_account", "activity_day"} <= tables
    assert store.latest_weight(1) == 80.0
    assert store.garmin_account(1) is None
    assert store.activity_days(1, date(2026, 12, 1), date(2026, 12, 2)) == []
    with sqlite3.connect(path.with_name(path.name + ".pre-v15")) as old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 14


def test_migration_v16_to_v17_adds_steps_goal_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "v16.db"
    conn = sqlite3.connect(path)
    for version, script in enumerate(_MIGRATIONS[:16], start=1):
        conn.executescript(f"BEGIN;{script}PRAGMA user_version = {version};COMMIT;")
    conn.execute(
        "INSERT INTO activity_day (person_id, day, total_kcal, steps, wellness, complete, synced_ts) "
        "VALUES (1, '2026-12-01', 2400, 9000, 1, 1, 5)"
    )
    conn.commit()
    conn.close()

    store = Store(path)

    with sqlite3.connect(path) as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == len(_MIGRATIONS) == 17
    day = date(2026, 12, 1)
    [row] = store.activity_days(1, day, day)
    assert (row.total_kcal, row.steps, row.steps_goal) == (2400, 9000, None)
    with sqlite3.connect(path.with_name(path.name + ".pre-v17")) as old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 16
        columns = {r[1] for r in old.execute("PRAGMA table_info(activity_day)")}
        assert "steps_goal" not in columns


def test_steps_goal_roundtrip_and_overwrite(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    day = date(2026, 12, 1)
    for goal in (4610, 6500, None):
        row = _day(day, steps_goal=goal)
        store.upsert_activity_days(1, [row])
        assert store.activity_days(1, day, day) == [row]


def test_account_roundtrip_upserts_and_hides_secrets_in_repr(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    assert store.garmin_account(1) is None
    store.save_garmin_account(_account())
    updated = _account(status="reconnect", last_sync_ts=123, last_error="x")
    store.save_garmin_account(updated)

    account = store.garmin_account(1)

    assert account == updated
    assert store.garmin_account(2) is None
    assert KEY_SENTINEL not in repr(account)
    assert TOKEN_SENTINEL not in repr(account)


def test_setters_change_only_their_fields(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_garmin_account(_account())
    store.save_garmin_account(_account(2))

    store.set_garmin_token(1, None, None)
    assert store.garmin_account(1) == _account(token=None, token_exp_ts=None)
    store.set_garmin_token(1, "new", 42)
    assert store.garmin_account(1) == _account(token="new", token_exp_ts=42)

    store.set_garmin_status(1, "reconnect", last_error="boom")
    assert store.garmin_account(1) == _account(
        token="new", token_exp_ts=42, status="reconnect", last_error="boom"
    )

    store.set_garmin_last_sync(1, 999)
    assert store.garmin_account(1) == _account(
        token="new", token_exp_ts=42, status="reconnect", last_sync_ts=999
    )

    store.set_garmin_status(1, "linked")
    assert store.garmin_account(1) == _account(token="new", token_exp_ts=42, last_sync_ts=999)
    assert store.garmin_account(2) == _account(2)


def test_delete_account_keeps_days_and_other_person(tmp_path: Path) -> None:
    path = tmp_path / "d.db"
    store = Store(path)
    store.save_garmin_account(_account())
    store.save_garmin_account(_account(2))
    row = _day(date(2026, 12, 1))
    store.upsert_activity_days(1, [row])

    store.delete_garmin_account(1)

    assert store.garmin_account(1) is None
    assert store.activity_days(1, row.day, row.day) == [row]
    assert store.garmin_account(2) == _account(2)
    with sqlite3.connect(path) as check:
        assert check.execute("SELECT person_id FROM garmin_account").fetchall() == [(2,)]


def test_upsert_overwrites_partial_day_and_keeps_none_and_zero(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    day = date(2026, 12, 1)
    partial = ActivityDay(day, None, 0, None, 0, None, False, "12:00", False, 1)
    store.upsert_activity_days(1, [partial])
    [read] = store.activity_days(1, day, day)
    assert read == partial
    assert read.total_kcal is None and read.active_kcal == 0 and read.steps == 0
    assert read.wellness is False and read.complete is False

    full = _day(day, synced_ts=2)
    store.upsert_activity_days(1, [full])
    [read] = store.activity_days(1, day, day)
    assert read == full
    assert read.wellness is True and read.complete is True

    store.upsert_activity_days(1, [partial])
    assert store.activity_days(1, day, day) == [partial]


def test_activity_days_range_is_inclusive_sorted_and_per_person(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    rows = [_day(date(2026, 12, n)) for n in (4, 1, 3, 2, 5)]
    store.upsert_activity_days(1, rows)
    other = _day(date(2026, 12, 3), steps=1)
    store.upsert_activity_days(2, [other])

    window = store.activity_days(1, date(2026, 12, 2), date(2026, 12, 4))

    assert [r.day for r in window] == [date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)]
    assert all(r.steps == 9000 for r in window)
    assert store.activity_days(2, date(2026, 12, 1), date(2026, 12, 5)) == [other]


def test_empty_upsert_does_not_bump_data_version(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    before = store.data_version
    store.upsert_activity_days(1, [])
    assert store.data_version == before
    store.upsert_activity_days(1, [_day(date(2026, 12, 1))])
    assert store.data_version == before + 1


@pytest.mark.parametrize("person_id", [0, 3])
def test_invalid_person_raises_value_error(tmp_path: Path, person_id: int) -> None:
    store = Store(tmp_path / "d.db")
    day = date(2026, 12, 1)
    with pytest.raises(ValueError):
        store.garmin_account(person_id)
    with pytest.raises(ValueError):
        store.save_garmin_account(_account(person_id))
    with pytest.raises(ValueError):
        store.set_garmin_token(person_id, None, None)
    with pytest.raises(ValueError):
        store.set_garmin_status(person_id, "linked")
    with pytest.raises(ValueError):
        store.set_garmin_last_sync(person_id, 1)
    with pytest.raises(ValueError):
        store.delete_garmin_account(person_id)
    with pytest.raises(ValueError):
        store.upsert_activity_days(person_id, [])
    with pytest.raises(ValueError):
        store.activity_days(person_id, day, day)


def test_activity_day_count_only_days_with_watch_data(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.upsert_activity_days(
        1,
        [
            _day(date(2026, 12, 1)),
            _day(date(2026, 12, 2), wellness=False),
            _day(date(2026, 12, 3), total_kcal=None),
            _day(date(2026, 12, 4), total_kcal=0),
        ],
    )
    assert store.activity_day_count(1) == 1
    assert store.activity_day_count(2) == 0
