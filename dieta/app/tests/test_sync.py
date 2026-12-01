from datetime import date
from pathlib import Path

from dieta.settings import Settings
from dieta.store import Store
from dieta.sync import stats
from dieta.zakupy_client import Purchase


def _store(tmp_path: Path) -> tuple[Store, Settings]:
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    store = Store(settings.db_path)
    day = date.today()
    store.replace_purchases([Purchase("n:0", "lidl", "ryż", ("ryż",), 3, 10.0, day, day, (day,), "food")])
    store.set_mapping("n:0", "rule", "ryż", "dry", "ryż")
    return store, settings


def test_stats_memo_skips_mappings_on_second_read(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    store, settings = _store(tmp_path)
    today = date.today()
    first = stats(store, settings, today)
    assert first

    calls = 0
    original = store.mappings

    def counting() -> list[object]:
        nonlocal calls
        calls += 1
        return original()  # type: ignore[return-value]

    monkeypatch.setattr(store, "mappings", counting)
    assert stats(store, settings, today) == first
    assert calls == 0


def test_stats_memo_recomputes_after_write(tmp_path: Path) -> None:
    store, settings = _store(tmp_path)
    today = date.today()
    assert stats(store, settings, today)
    store.set_mapping("n:0", "excluded", None, None, "ryż")
    assert stats(store, settings, today) == []


def test_stats_returns_fresh_list(tmp_path: Path) -> None:
    store, settings = _store(tmp_path)
    today = date.today()
    got = stats(store, settings, today)
    got.clear()
    assert stats(store, settings, today)
