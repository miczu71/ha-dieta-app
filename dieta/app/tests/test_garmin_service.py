"""Testy serwisu Garmin: fałszywy ``http`` i zegar, bez sieci i sleep. Dane syntetyczne."""

import base64
import json
import logging
from datetime import date, timedelta
from pathlib import Path

import pytest

from dieta import garmin
from dieta.garmin import HttpResult
from dieta.garmin_service import GarminService, Outcome, reconnect_pushed_key
from dieta.store import GarminAccount, Store

PID = 1
KEY = "SYNTH-KEY-0123456789abcdef"
NOW = 1_800_000_000
DAY = 86_400


def jwt(exp: int) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{payload}.c2ln"


def summaries(days: list[date]) -> HttpResult:
    data = [{"calendarDate": d.isoformat(), "calories": {"burnedTotal": 2000}, "steps": {}} for d in days]
    return HttpResult(200, json.dumps({"data": data}))


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> float:
        return self.t


class FakeGarmin:
    """Kolejki odpowiedzi; pusta kolejka wymiany = 200 z nowym tokenem, dni = 200 z dwoma dniami."""

    def __init__(self) -> None:
        self.token_res: list[HttpResult] = []
        self.summary_res: list[HttpResult] = []
        self.exchanged_keys: list[str] = []
        self.queries: list[dict[str, str]] = []
        self.on_summary = lambda: None
        self.tokens = 0

    def __call__(self, method, url, *, params=None, headers=None) -> HttpResult:  # type: ignore[no-untyped-def]
        if url == garmin.URL_TOKEN:
            self.exchanged_keys.append(headers["Authorization"].removeprefix("ApiKey "))
            if self.token_res:
                return self.token_res.pop(0)
            self.tokens += 1
            return HttpResult(200, jwt(NOW + 365 * DAY + self.tokens))
        self.queries.append(dict(params or {}))
        self.on_summary()
        if self.summary_res:
            return self.summary_res.pop(0)
        today = date.fromtimestamp(NOW)
        return summaries([today - timedelta(days=1), today])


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


def _start_param(fake: FakeGarmin) -> str:
    return fake.queries[-1]["startDate"]


def test_fresh_last_sync_fetches_three_days(svc: GarminService, fake: FakeGarmin) -> None:
    _linked(svc)
    assert svc.sync(PID).code == "ok"
    assert _start_param(fake) == (date.fromtimestamp(NOW) - timedelta(days=2)).isoformat()


def test_gap_of_10_days_closes_the_gap(svc: GarminService, fake: FakeGarmin, clock: Clock) -> None:
    _linked(svc)
    clock.t = NOW + 10 * DAY
    assert svc.sync(PID).code == "ok"
    assert _start_param(fake) == (date.fromtimestamp(NOW + 10 * DAY) - timedelta(days=11)).isoformat()


def test_gap_of_90_days_is_capped_at_30(svc: GarminService, fake: FakeGarmin, clock: Clock) -> None:
    _linked(svc)
    clock.t = NOW + 90 * DAY
    assert svc.sync(PID).code == "ok"
    assert _start_param(fake) == (date.fromtimestamp(NOW + 90 * DAY) - timedelta(days=30)).isoformat()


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
    fake.token_res = [HttpResult(200, "tok.en.synth")]
    _linked(svc)
    fake.summary_res = [HttpResult(401, ""), HttpResult(401, "")]
    svc.sync(PID)
    view = svc.view(PID)
    text = repr(view) + repr(store.garmin_account(PID)) + caplog.text
    assert KEY not in text
    assert "tok.en.synth" not in text
    assert view.last_error is not None
    assert view.count == 2
