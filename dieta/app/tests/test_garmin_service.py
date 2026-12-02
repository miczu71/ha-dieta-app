"""Testy serwisu Garmin: fałszywy ``http`` i zegar, bez sieci i sleep. Dane syntetyczne."""

import json
import logging
from datetime import date, timedelta
from pathlib import Path

import pytest
from garmin_fakes import DAY, KEY, NOW, Clock, FakeGarmin, jwt, summaries

from dieta.garmin import HttpResult
from dieta.garmin_service import GarminService, Outcome, reconnect_pushed_key
from dieta.store import GarminAccount, Store

PID = 1


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


@pytest.fixture
def fake() -> FakeGarmin:
    return FakeGarmin()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def svc(store: Store, fake: FakeGarmin, clock: Clock) -> GarminService:
    return GarminService(store, http=fake, now=clock)


def _linked(svc: GarminService) -> None:
    assert svc.connect(PID, f"  {KEY}  ").code == "ok"


# --- połączenie ------------------------------------------------------------------------------------


def test_connect_ok_links_and_fetches_31_days(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    result = svc.connect(PID, f"  {KEY}  ")
    assert result == Outcome("ok", 2)
    acc = store.garmin_account(PID)
    assert acc is not None and acc.status == "linked" and acc.api_key == KEY
    assert fake.exchanged_keys == [KEY]
    today = date.fromtimestamp(NOW)
    start = (today - timedelta(days=30)).isoformat()
    assert fake.queries == [{"startDate": start, "endDate": today.isoformat()}]
    rows = {r.day: r.complete for r in store.activity_days(PID, date.min, date.max)}
    assert rows == {today - timedelta(days=1): True, today: False}


def test_bad_key_keeps_working_account(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    _linked(svc)
    before = store.garmin_account(PID)
    fake.token_res = [HttpResult(401, "")]
    assert svc.connect(PID, "OTHER-KEY-0123456789abcdef") == Outcome("bad_key")
    assert store.garmin_account(PID) == before


def test_bad_key_without_account_stores_nothing(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    fake.token_res = [HttpResult(403, "")]
    assert svc.connect(PID, KEY) == Outcome("bad_key")
    assert store.garmin_account(PID) is None


def test_rate_limit_and_server_error(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    fake.token_res = [HttpResult(429, "")]
    assert svc.connect(PID, KEY) == Outcome("rate_limited")
    fake.token_res = [HttpResult(500, "")]
    assert svc.connect(PID, KEY) == Outcome("error")
    assert store.garmin_account(PID) is None


def test_connect_clears_reconnect_flag(svc: GarminService, store: Store) -> None:
    store.set_meta(reconnect_pushed_key(PID), "1")
    _linked(svc)
    assert not store.get_meta(reconnect_pushed_key(PID))


# --- token -----------------------------------------------------------------------------------------


def test_valid_token_from_db_means_no_exchange(svc: GarminService, fake: FakeGarmin) -> None:
    _linked(svc)
    assert svc.sync(PID).code == "ok"
    assert len(fake.exchanged_keys) == 1


def test_expired_token_triggers_one_exchange(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    _linked(svc)
    store.set_garmin_token(PID, "old.token.x", NOW - 1)
    assert svc.sync(PID).code == "ok"
    assert len(fake.exchanged_keys) == 2


def test_401_on_db_token_exchanges_and_succeeds(svc: GarminService, fake: FakeGarmin) -> None:
    _linked(svc)
    fake.summary_res = [HttpResult(401, ""), summaries([date.fromtimestamp(NOW)])]
    assert svc.sync(PID) == Outcome("ok", 1)
    assert len(fake.exchanged_keys) == 2


def test_401_after_fresh_exchange_means_reconnect(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    _linked(svc)
    fake.summary_res = [HttpResult(401, ""), HttpResult(401, "")]
    assert svc.sync(PID).code == "reconnect"
    acc = store.garmin_account(PID)
    assert acc is not None and acc.status == "reconnect"
    assert len(fake.exchanged_keys) == 2


# --- zakres dni -------------------------------------------------------------------------------------


@pytest.mark.parametrize("later_days", [0, 10, 90])
def test_sync_always_fetches_30_days_back(
    svc: GarminService, fake: FakeGarmin, clock: Clock, later_days: int
) -> None:
    _linked(svc)
    clock.t = NOW + later_days * DAY
    before = len(fake.queries)
    assert svc.sync(PID).code == "ok"
    today = date.fromtimestamp(NOW + later_days * DAY)
    start = (today - timedelta(days=30)).isoformat()
    assert fake.queries[before:] == [{"startDate": start, "endDate": today.isoformat()}]


# --- dzień pełny ------------------------------------------------------------------------------------


def _one_day(day: date, until: str | None) -> HttpResult:
    row = {"calendarDate": day.isoformat(), "wellnessChronology": {"endTimestampLocal": until}}
    return HttpResult(200, json.dumps({"data": [row]}))


@pytest.mark.parametrize(
    ("offset", "time", "complete"),
    [
        (1, "T00:00:00.0", True),
        (1, " 00:00 +01", True),
        (1, "T01:00:00Z", True),
        (0, "T23:59:00", True),
        (0, " 23:59", True),
        (0, "T23:58:59", False),
        (0, "T18:09:00.0", False),
        (-1, "T23:59:00", False),
    ],
)
def test_past_day_is_complete_only_when_data_reaches_its_end(
    svc: GarminService, store: Store, fake: FakeGarmin, offset: int, time: str, complete: bool
) -> None:
    day = date.fromtimestamp(NOW) - timedelta(days=3)
    fake.summary_res = [_one_day(day, (day + timedelta(days=offset)).isoformat() + time)]
    assert svc.connect(PID, KEY).code == "ok"
    [row] = store.activity_days(PID, date.min, date.max)
    assert row.complete is complete


@pytest.mark.parametrize("until", [None, "", "smiec", "23:59", "2999-13-40T23:59:00", "2999-01-01T99:00"])
def test_past_day_without_readable_end_is_incomplete(
    svc: GarminService, store: Store, fake: FakeGarmin, until: str | None
) -> None:
    fake.summary_res = [_one_day(date.fromtimestamp(NOW) - timedelta(days=3), until)]
    assert svc.connect(PID, KEY).code == "ok"
    [row] = store.activity_days(PID, date.min, date.max)
    assert row.complete is False


def test_today_is_never_complete(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    today = date.fromtimestamp(NOW)
    fake.summary_res = [_one_day(today, f"{(today + timedelta(days=1)).isoformat()}T00:00:00.0")]
    assert svc.connect(PID, KEY).code == "ok"
    [row] = store.activity_days(PID, date.min, date.max)
    assert row.complete is False


# --- przełącznik TDEE ------------------------------------------------------------------------------


def test_use_tdee_default_and_switch(svc: GarminService) -> None:
    assert svc.view(PID).use_tdee is True
    assert svc.set_use_tdee(PID, False) == Outcome("tdee_off")
    assert svc.view(PID).use_tdee is False
    assert svc.view(2).use_tdee is True
    assert svc.set_use_tdee(PID, True) == Outcome("tdee_on")
    assert svc.view(PID).use_tdee is True


def test_use_tdee_off_survives_reconnect(svc: GarminService) -> None:
    _linked(svc)
    svc.set_use_tdee(PID, False)
    svc.disconnect(PID)
    _linked(svc)
    assert svc.view(PID).use_tdee is False


# --- odłączenie i wyścigi --------------------------------------------------------------------------


def test_disconnect_keeps_days(svc: GarminService, store: Store) -> None:
    _linked(svc)
    assert svc.disconnect(PID) == Outcome("disconnected")
    assert store.garmin_account(PID) is None
    assert len(store.activity_days(PID, date.min, date.max)) == 2


def test_disconnect_during_http_writes_nothing(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    fake.summary_res = [summaries([])]
    svc.connect(PID, KEY)  # konto bez dni
    fake.summary_res = [summaries([date.fromtimestamp(NOW)])]
    fake.on_summary = lambda: store.delete_garmin_account(PID)
    assert svc.sync(PID) == Outcome("not_connected")
    assert store.garmin_account(PID) is None
    assert store.activity_days(PID, date.min, date.max) == []


def test_key_swap_during_http_writes_nothing(svc: GarminService, store: Store, fake: FakeGarmin) -> None:
    fake.summary_res = [summaries([])]
    svc.connect(PID, KEY)
    fake.summary_res = [summaries([date.fromtimestamp(NOW)])]

    def swap() -> None:
        acc = store.garmin_account(PID)
        assert acc is not None
        other = GarminAccount(PID, "SWAP-KEY-0123456789abcdef", None, None, "linked", None, None)
        store.save_garmin_account(other)

    fake.on_summary = swap
    assert svc.sync(PID) == Outcome("not_connected")
    assert store.activity_days(PID, date.min, date.max) == []


# --- sekrety ---------------------------------------------------------------------------------------


def test_secrets_never_leak(
    svc: GarminService, store: Store, fake: FakeGarmin, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    token = jwt(NOW + DAY)
    fake.token_res = [HttpResult(200, token)]
    _linked(svc)
    fake.summary_res = [HttpResult(401, ""), HttpResult(401, "")]
    svc.sync(PID)
    view = svc.view(PID)
    text = repr(view) + repr(store.garmin_account(PID)) + caplog.text
    assert KEY not in text
    assert token not in text
    assert view.last_error is not None
    assert KEY not in view.last_error and "http" in view.last_error and "://" not in view.last_error
    assert view.count == 2
