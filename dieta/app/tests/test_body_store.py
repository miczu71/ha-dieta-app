import sqlite3
from datetime import date
from pathlib import Path

from dieta.store import _MIGRATIONS, BodyRow, Store


def _row(ts: int, **kw: object) -> BodyRow:
    base: dict[str, object] = {"ts": ts, "source": "zepp", "weight_kg": 80.0}
    base.update(kw)
    return BodyRow(**base)  # type: ignore[arg-type]


def test_migration_from_v11(tmp_path: Path) -> None:
    path = tmp_path / "dieta.sqlite"
    with sqlite3.connect(path) as conn:
        for v, script in enumerate(_MIGRATIONS[:11], start=1):
            conn.executescript(f"BEGIN;{script}PRAGMA user_version = {v};COMMIT;")
        conn.execute("INSERT INTO weight (person_id, day, kg) VALUES (1, '2026-01-01', 70.0)")
    conn.close()
    store = Store(path)
    assert (tmp_path / "dieta.sqlite.pre-v12").exists()
    with sqlite3.connect(path) as check:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 17
        tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"zepp_account", "body_measurement"} <= tables
        assert check.execute("SELECT source FROM weight").fetchone()[0] == "manual"
    assert store.latest_weight(1) == 70.0


def test_body_measurements_dedupe_order_since(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.sqlite")
    assert store.add_body_measurements(1, [_row(2000), _row(1000)]) == 2
    assert store.add_body_measurements(1, [_row(2000), _row(3000)]) == 1
    assert [r.ts for r in store.body_measurements(1)] == [1000, 2000, 3000]
    assert [r.ts for r in store.body_measurements(1, since_ts=2000)] == [2000, 3000]
    assert store.body_measurements(2) == []


def test_add_weight_if_not_manual(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.sqlite")
    d = date(2026, 5, 1)
    assert store.add_weight_if_not_manual(1, d, 80.0) is True
    assert store.add_weight_if_not_manual(1, d, 79.0) is True  # zepp nadpisuje zepp
    assert store.weights(1) == [(d, 79.0)]
    store.add_weight(1, d, 75.0)  # ręczny przejmuje
    assert store.add_weight_if_not_manual(1, d, 70.0) is False
    assert store.weights(1) == [(d, 75.0)]
