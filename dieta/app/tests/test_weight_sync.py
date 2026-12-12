"""Import wagi i składu ciała z encji Weight Sync (bez sieci: ``fetch`` to słownik)."""

import io
import urllib.error
from datetime import datetime
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from dieta import weight_sync
from dieta.store import Store

ISO = "2026-03-10T08:00:00+00:00"  # dane zmyślone
TS = int(datetime.fromisoformat(ISO).timestamp())
DAY = datetime.fromtimestamp(TS).date()
VALUES = {
    "weight": "70.5",
    "fat": "20.0",
    "muscle": "50.0",
    "water": "55.0",
    "bone": "3.0",
    "visceral": "8",
    "bmr": "1500",
    "bmi": "22.0",
    "impedance": "500",
    "body_score": "75",
    "metabolic_age": "30",
}


def _states(pid: int = 1, **override: str) -> dict[str, dict[str, Any]]:
    states = {f"sensor.weight_sync_p{pid}_measured": {"state": ISO, "attributes": {}}}
    for key, value in (VALUES | override).items():
        states[f"sensor.weight_sync_p{pid}_{key}"] = {"state": value, "attributes": {"measured_at": ISO}}
    return states


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "d.sqlite")


def test_imports_measurement_and_daily_weight(store: Store) -> None:
    states = _states()
    assert weight_sync.sync_once(store, states.get) == 1
    [row] = store.body_measurements(1)
    assert (row.ts, row.weight_kg, row.fat_pct, row.muscle_pct, row.water_pct) == (
        TS, 70.5, 20.0, 50.0, 55.0,
    )  # fmt: skip
    assert (row.bone_kg, row.visceral, row.bmr_kcal, row.bmi) == (3.0, 8.0, 1500.0, 22.0)
    assert (row.impedance, row.body_score, row.metabolic_age) == (500.0, 75.0, 30.0)
    assert store.weights(1) == [(DAY, 70.5)]
    assert store.body_measurements(2) == []
    assert weight_sync.sync_once(store, states.get) == 0  # to samo ważenie drugi raz


def test_second_person(store: Store) -> None:
    assert weight_sync.sync_once(store, _states(2).get) == 1
    assert store.latest_weight(2) == 70.5
    assert store.latest_weight(1) is None


def test_manual_weight_wins(store: Store) -> None:
    store.add_weight(1, DAY, 80.0)
    weight_sync.sync_once(store, _states().get)
    assert store.weights(1) == [(DAY, 80.0)]


@pytest.mark.parametrize("measured", ["unknown", "unavailable", "śmieci"])
def test_no_measurement_time_imports_nothing(store: Store, measured: str) -> None:
    states = _states()
    states["sensor.weight_sync_p1_measured"]["state"] = measured
    assert weight_sync.sync_once(store, states.get) == 0
    assert store.latest_weight(1) is None


@pytest.mark.parametrize("kg", ["unknown", "unavailable", "nan", "0", "999"])
def test_bad_weight_imports_nothing(store: Store, kg: str) -> None:
    assert weight_sync.sync_once(store, _states(weight=kg).get) == 0
    assert store.body_measurements(1) == []
    assert store.latest_weight(1) is None


def test_missing_or_stale_composition_is_empty(store: Store) -> None:
    states = _states(fat="unknown")
    states["sensor.weight_sync_p1_water"]["attributes"]["measured_at"] = "2026-04-01T06:00:00+00:00"
    del states["sensor.weight_sync_p1_bone"]
    weight_sync.sync_once(store, states.get)
    [row] = store.body_measurements(1)
    assert (row.fat_pct, row.water_pct, row.bone_kg, row.muscle_pct) == (None, None, None, 50.0)


def test_stale_weight_waits_for_next_round(store: Store) -> None:
    states = _states()
    states["sensor.weight_sync_p1_weight"]["attributes"]["measured_at"] = "2026-04-01T06:00:00+00:00"
    assert weight_sync.sync_once(store, states.get) == 0
    assert store.body_measurements(1) == []


def test_same_ts_as_old_zepp_import_is_not_duplicated(store: Store) -> None:
    weight_sync.sync_once(store, _states().get)
    assert store.body_measurements(1)[0].source == "zepp"  # klucz (osoba, ts, źródło) jak w historii


def test_default_fetch_without_token_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert weight_sync.fetch_state("sensor.weight_sync_p1_measured") is None


def test_read_error_skips_person_until_next_round(store: Store) -> None:
    states = _states() | _states(2)

    def flaky(entity_id: str) -> dict[str, Any] | None:
        if entity_id == "sensor.weight_sync_p1_fat":
            raise weight_sync.ReadError("HTTP 502")
        return states.get(entity_id)

    assert weight_sync.sync_once(store, flaky) == 1  # druga osoba nie czeka na pierwszą
    assert store.body_measurements(1) == []
    assert weight_sync.sync_once(store, states.get) == 1
    assert store.body_measurements(1)[0].fat_pct == 20.0


def test_daily_weight_is_restored_after_partial_write(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    states = _states()
    with monkeypatch.context() as patch:
        patch.setattr(store, "add_weight_if_not_manual", lambda *a: (_ for _ in ()).throw(OSError()))
        assert weight_sync.sync_once(store, states.get) == 0
    weight_sync.sync_once(store, states.get)
    assert store.weights(1) == [(DAY, 70.5)]


def test_fetch_state_calls_core_and_separates_missing_from_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPERVISOR_TOKEN", "T0KEN")
    seen: list[tuple[str, str | None]] = []
    outcome: list[Any] = [b'{"state": "1"}']

    def urlopen(request: Any, timeout: int) -> Any:
        seen.append((request.full_url, request.get_header("Authorization")))
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return io.BytesIO(outcome[0])

    monkeypatch.setattr(weight_sync.urllib.request, "urlopen", urlopen)
    assert weight_sync.fetch_state("sensor.x") == {"state": "1"}
    assert seen == [("http://supervisor/core/api/states/sensor.x", "Bearer T0KEN")]
    outcome[0] = urllib.error.HTTPError("u", 404, "n", Message(), None)
    assert weight_sync.fetch_state("sensor.x") is None
    for failure in (urllib.error.HTTPError("u", 502, "n", Message(), None), OSError(), b"<html>"):
        outcome[0] = failure
        with pytest.raises(weight_sync.ReadError) as error:
            weight_sync.fetch_state("sensor.x")
        assert "T0KEN" not in str(error.value)
