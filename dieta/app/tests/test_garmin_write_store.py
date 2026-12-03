import sqlite3
from pathlib import Path

from garmin_write_fakes import DAY, NOW, body

from dieta.store import _MIGRATIONS, GarminWriteAccount, Store

TOKENS = "SENTINEL-TOKENS"


def _account(person_id: int = 1) -> GarminWriteAccount:
    return GarminWriteAccount(person_id, TOKENS, "linked", None, NOW, None, False)


def test_migration_v15_to_v16_adds_tables_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "v15.db"
    conn = sqlite3.connect(path)
    for version, script in enumerate(_MIGRATIONS[:15], start=1):
        conn.executescript(f"BEGIN;{script}PRAGMA user_version = {version};COMMIT;")
    conn.execute("INSERT INTO weight (person_id, day, kg) VALUES (1, '2026-12-01', 80)")
    conn.commit()
    conn.close()

    store = Store(path)

    with sqlite3.connect(path) as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == len(_MIGRATIONS) == 16
        tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"garmin_write_account", "garmin_weight_push"} <= tables
    assert store.latest_weight(1) == 80.0
    assert store.garmin_write_account(1) is None
    with sqlite3.connect(path.with_name(path.name + ".pre-v16")) as old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 15


def test_account_roundtrip_hides_tokens_in_repr(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_garmin_write_account(_account())
    account = store.garmin_write_account(1)
    assert account == _account()
    assert account is not None and account.backfill_done is False
    assert TOKENS not in repr(account)
    assert store.garmin_write_account(2) is None


def test_pending_weights_filters_source_weight_window_and_pushed(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_garmin_write_account(_account())
    store.add_body_measurements(
        1,
        [
            body(NOW - 100 * DAY),
            body(NOW - 3 * DAY),
            body(NOW - 2 * DAY, source="manual"),
            body(NOW - DAY, weight=None),
            body(NOW - DAY + 1, weight=0.0),
            body(NOW - 4 * DAY),
        ],
    )
    store.add_body_measurements(2, [body(NOW)])
    since = NOW - 90 * DAY
    assert [r.ts for r in store.garmin_pending_weights(1, since)] == [NOW - 4 * DAY, NOW - 3 * DAY]
    assert store.record_garmin_weight_push(1, NOW - 4 * DAY, NOW, expected_tokens=TOKENS, tokens="new")
    assert [r.ts for r in store.garmin_pending_weights(1, since)] == [NOW - 3 * DAY]
    assert store.garmin_pushed_count(1) == 1
    account = store.garmin_write_account(1)
    assert account is not None and account.tokens_json == "new" and account.last_push_ts == NOW


def test_writes_with_stale_tokens_are_refused(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_garmin_write_account(_account())
    assert not store.record_garmin_weight_push(1, 5, NOW, expected_tokens="stale", tokens="new")
    assert not store.set_garmin_write_result(
        1, expected_tokens="stale", tokens="new", status="relogin", last_error="x"
    )
    assert store.garmin_write_account(1) == _account()
    assert store.garmin_pushed_count(1) == 0


def test_delete_removes_account_and_push_rows_of_that_person(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    for pid in (1, 2):
        store.save_garmin_write_account(_account(pid))
        assert store.record_garmin_weight_push(pid, 5, NOW, expected_tokens=TOKENS, tokens=TOKENS)
    store.delete_garmin_write_account(1)
    assert store.garmin_write_account(1) is None and store.garmin_pushed_count(1) == 0
    assert store.garmin_write_account(2) is not None and store.garmin_pushed_count(2) == 1
