"""Trasy i sekcja „Konto Garmin”. Sieć fałszywa: ``FakeGarmin`` przez ``garmin_http``."""

import logging
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from garmin_fakes import KEY, NOW, FakeGarmin

from dieta.garmin import HttpResult
from dieta.settings import Settings
from dieta.store import ActivityDay, GarminAccount, Profile, Store
from dieta.web.app import create_app
from dieta.web.garmin import banner


@pytest.fixture
def fake() -> FakeGarmin:
    return FakeGarmin()


def _client(tmp_path: Path, fake: FakeGarmin, *, zepp_enabled: bool = True) -> TestClient:
    s = Settings(
        data_dir=tmp_path, log_level="info", dev=True, person_1_name="Ala", person_2_name="Ola",
        zepp_enabled=zepp_enabled,
    )  # fmt: skip
    app = create_app(s, garmin_http=fake, garmin_now=lambda: NOW)
    return TestClient(app, follow_redirects=False)


def _loc(r: object) -> str:
    return r.headers["location"]  # type: ignore[attr-defined,no-any-return]


def _connect(c: TestClient, pid: int = 1, key: str = KEY):  # type: ignore[no-untyped-def]
    return c.post(f"/garmin/{pid}/connect", data={"api_key": key})


def _token(tmp_path: Path, pid: int = 1) -> str:
    acc = Store(tmp_path / "dieta.db").garmin_account(pid)
    assert acc is not None and acc.token is not None
    return acc.token


def test_connect_ok_redirects_and_shows_banner(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    r = _connect(c, key=f"  {KEY}  ")
    assert r.status_code == 303
    assert _loc(r) == "../../profile?garmin=ok&n=2&p=1"
    html = c.get(_loc(r).replace("../../", "/")).text
    assert "Zsynchronizowano dni: 2." in html and 'role="status"' in html
    assert "Połączono." in html and "Synchronizuj teraz" in html
    assert fake.exchanged_keys == [KEY]


def test_bad_key_shows_alert_and_no_account(tmp_path: Path, fake: FakeGarmin) -> None:
    fake.token_res = [HttpResult(401, "")]
    c = _client(tmp_path, fake)
    r = _connect(c)
    assert _loc(r) == "../../profile?garmin=bad_key&p=1"
    html = c.get(_loc(r).replace("../../", "/")).text
    assert "Klucz odrzucony" in html and 'role="alert"' in html
    assert "Połącz konto" in html
    assert Store(tmp_path / "dieta.db").garmin_account(1) is None


def test_empty_key_skips_service(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    assert _loc(c.post("/garmin/1/connect", data={"api_key": "   "})) == "../../profile?garmin=bad_key&p=1"
    assert _loc(c.post("/garmin/1/connect")) == "../../profile?garmin=bad_key&p=1"
    assert fake.exchanged_keys == [] and fake.queries == []


def test_sync_and_disconnect_routes(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    _connect(c)
    assert _loc(c.post("/garmin/1/sync")) == "../../profile?garmin=ok&n=2&p=1"
    assert _loc(c.post("/garmin/1/disconnect")) == "../../profile?garmin=disconnected&p=1"
    html = c.get("/profile?garmin=disconnected&p=1").text
    assert "Konto Garmin rozłączone (historia dni zostaje)." in html


def test_sync_without_account_is_not_connected(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    r = c.post("/garmin/1/sync")
    assert _loc(r) == "../../profile?garmin=not_connected&p=1"
    assert "Konto Garmin nie jest połączone." in c.get("/profile?garmin=not_connected&p=1").text


def test_reconnect_state_renders_key_form(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    _connect(c)
    Store(tmp_path / "dieta.db").set_garmin_status(1, "reconnect", last_error="odrzucone uwierzytelnienie")
    html = c.get("/profile").text
    assert "Klucz do odnowienia" in html and 'name="api_key"' in html and 'type="password"' in html
    assert _loc(c.post("/garmin/1/sync")) == "../../profile?garmin=reconnect&p=1"


def test_rate_limit_and_error_banners(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    fake.token_res = [HttpResult(429, "")]
    assert _loc(_connect(c)) == "../../profile?garmin=rate_limited&p=1"
    assert "Garmin ogranicza liczbę zapytań" in c.get("/profile?garmin=rate_limited&p=1").text
    fake.token_res = [HttpResult(500, "")]
    assert _loc(_connect(c)) == "../../profile?garmin=error&p=1"
    assert "Nie udało się pobrać danych z Garmina" in c.get("/profile?garmin=error&p=1").text


@pytest.mark.parametrize("path", ["connect", "sync", "disconnect", "tdee"])
def test_unknown_person_is_404(tmp_path: Path, fake: FakeGarmin, path: str) -> None:
    c = _client(tmp_path, fake)
    assert c.post(f"/garmin/3/{path}", data={"api_key": KEY}).status_code == 404


def test_unknown_banner_code_ignored(tmp_path: Path, fake: FakeGarmin) -> None:
    html = _client(tmp_path, fake).get("/profile?garmin=<script>&p=1").text
    assert "<script>" not in html
    assert banner("<script>", "", "1") is None


def test_secrets_never_leak(tmp_path: Path, fake: FakeGarmin, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    c = _client(tmp_path, fake)
    r = _connect(c)
    token = _token(tmp_path)
    secrets = (KEY, token)
    for path in ("/profile?garmin=ok&n=2&p=1", "/profile"):
        html = c.get(path).text
        for secret in secrets:
            assert secret not in html and secret not in _loc(r)
    fake.token_res = [HttpResult(401, "")]
    r = c.post("/garmin/1/connect", data={"api_key": "SYNTH-OTHER-KEY-000000"})
    for secret in (KEY, token, "SYNTH-OTHER-KEY-000000"):
        assert secret not in _loc(r) and secret not in c.get("/profile").text
        assert secret not in caplog.text


@pytest.mark.parametrize("status", [401, 500])
def test_secrets_never_leak_on_failed_sync(
    tmp_path: Path, fake: FakeGarmin, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    caplog.set_level(logging.DEBUG)
    c = _client(tmp_path, fake)
    _connect(c)
    token = _token(tmp_path)
    fake.summary_res = [HttpResult(status, "body-" + KEY), HttpResult(status, "body-" + KEY)]
    r = c.post("/garmin/1/sync")
    html = c.get(_loc(r).replace("../../", "/")).text
    assert ("Klucz do odnowienia" in html) == (status == 401)
    assert f"http {status}" in html
    new_token = Store(tmp_path / "dieta.db").garmin_account(1).token  # type: ignore[union-attr]
    for secret in (KEY, token, new_token):
        assert secret is not None
        assert secret not in _loc(r) and secret not in html and secret not in caplog.text


def test_other_person_banner_not_shown(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    _connect(c, pid=1)
    r = c.post("/garmin/2/disconnect")
    assert _loc(r) == "../../profile?garmin=disconnected&p=2"
    html = c.get(_loc(r).replace("../../", "/")).text
    assert "Konto Garmin rozłączone" in html
    assert "Połączono z Garminem." not in html


def test_section_visible_when_zepp_disabled(tmp_path: Path, fake: FakeGarmin) -> None:
    html = _client(tmp_path, fake, zepp_enabled=False).get("/profile").text
    assert "Konto Garmin" in html and 'name="api_key"' in html


def test_banner_ignores_non_ascii_digits_and_huge_numbers() -> None:
    assert banner("ok", "²", "²") is not None
    assert banner("ok", "9" * 5000, "9" * 5000) is not None  # bez ValueError
    assert banner("unknown", "1", "1") is None


def _checkbox(html: str) -> str:
    return re.findall(r'<input[^>]*name="use_tdee"[^>]*>', html)[0]


def test_tdee_route_switches_and_shows_banner(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    _connect(c)
    assert "checked" in _checkbox(c.get("/profile").text)
    r = c.post("/garmin/1/tdee")
    assert r.status_code == 303 and _loc(r) == "../../profile?garmin=tdee_off&p=1"
    html = c.get(_loc(r).replace("../../", "/")).text
    assert "Cel liczony z aktywności w profilu (BMR × PAL)." in html and 'role="status"' in html
    assert "checked" not in _checkbox(html)
    r = c.post("/garmin/1/tdee", data={"use_tdee": "on"})
    assert _loc(r) == "../../profile?garmin=tdee_on&p=1"
    html = c.get(_loc(r).replace("../../", "/")).text
    assert "Cel liczony z TDEE Garmina (gdy jest dość danych)." in html
    assert "checked" in _checkbox(html)


def test_tdee_checkbox_only_with_account(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    assert 'name="use_tdee"' not in c.get("/profile").text
    _connect(c)
    assert c.get("/profile").text.count('name="use_tdee"') == 1
    Store(tmp_path / "dieta.db").set_garmin_status(1, "reconnect")
    html = c.get("/profile").text
    assert html.count('name="use_tdee"') == 1 and 'action="garmin/1/tdee"' in html
    c.post("/garmin/1/disconnect")
    assert 'name="use_tdee"' not in c.get("/profile").text


def test_card_shows_garmin_tdee_only_with_enough_days(tmp_path: Path, fake: FakeGarmin) -> None:
    c = _client(tmp_path, fake)
    store = Store(tmp_path / "dieta.db")
    today = date.today()
    store.save_profile(
        Profile(1, "f", date(today.year - 35, 1, 1), 168.0, 3, "maintain", 0.0, None, None, 0.3)
    )
    store.add_weight(1, today, 70.0)
    store.save_garmin_account(GarminAccount(1, KEY, None, None, "linked", None, None))
    days = [
        ActivityDay(today - timedelta(days=i), 2500, None, None, None, None, True, None, True, 0)
        for i in range(1, 11)
    ]
    store.upsert_activity_days(1, days[:9])
    assert "TDEE: Garmin" not in c.get("/profile").text
    store.upsert_activity_days(1, days[9:])
    assert "TDEE: Garmin, średnia 14 dni (10 dni)" in c.get("/profile").text
    c.post("/garmin/1/tdee")
    assert "TDEE: Garmin, średnia" not in c.get("/profile").text
