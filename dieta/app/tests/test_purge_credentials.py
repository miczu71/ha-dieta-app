"""Po usunięciu Zepp i zapisu do Garmina ich tokeny nie zostają w bazie ani w jej kopiach."""

import sqlite3
from contextlib import closing
from pathlib import Path

from dieta.store import BodyRow, Store

SECRET = "SEKRETNY-TOKEN-0123456789"


def _plant(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO zepp_account (person_id, device_id, cookies_json, app_token, status) "
            "VALUES (1, 'dev', ?, ?, 'linked')",
            (SECRET, SECRET),
        )
        conn.execute(
            "INSERT INTO garmin_write_account (person_id, tokens_json, status, linked_ts) "
            "VALUES (1, ?, 'linked', 1)",
            (SECRET,),
        )


def test_start_removes_tokens_from_database_and_copies(tmp_path: Path) -> None:
    path = tmp_path / "dieta.sqlite"
    Store(path).add_body_measurements(1, [BodyRow(ts=1000, source="zepp", weight_kg=70.0)])
    copy = tmp_path / "dieta.sqlite.pre-v17"
    _plant(path)
    copy.write_bytes(path.read_bytes())

    store = Store(path)

    assert len(store.body_measurements(1)) == 1
    for file in (path, copy):
        assert SECRET.encode() not in file.read_bytes(), file.name
        with closing(sqlite3.connect(file)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM body_measurement").fetchone()[0] == 1


def test_damaged_copy_does_not_block_start(tmp_path: Path) -> None:
    path = tmp_path / "dieta.sqlite"
    Store(path)
    (tmp_path / "dieta.sqlite.pre-v12").write_bytes(b"to nie jest baza")
    Store(path)
