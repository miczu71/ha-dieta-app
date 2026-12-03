"""Trasy i sekcja „Zapis ważeń do Garmina”. Fałszywy klient zapisu; wysyłka „w tle” synchronicznie."""

import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from garmin_write_fakes import DAY, EMAIL, NOW, PW, SECRETS, Clock, FakeWriteClient, body

from dieta.garmin_write import GarminWriteService
from dieta.garmin_write_client import AuthFailed, RateLimited, WriteError
from dieta.settings import Settings
from dieta.store import Store
from dieta.web.app import create_app


@pytest.fixture
def fake() -> FakeWriteClient:
    return FakeWriteClient()


def _client(tmp_path: Path, fake: FakeWriteClient) -> TestClient:
    settings = Settings(
        data_dir=tmp_path, log_level="info", dev=True, person_1_name="Ala", person_2_name="Ola"
    )
    store = Store(settings.db_path)
    writer = GarminWriteService(
        store, settings, client=fake, now=Clock(), sleep=lambda _: None, spawn=lambda job: job()
    )
    return TestClient(create_app(settings, garmin_writer=writer), follow_redirects=False)


def _store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


def _login(c: TestClient, pid: int = 1):  # type: ignore[no-untyped-def]
    return c.post(f"/garmin-zapis/{pid}/login", data={"email": EMAIL, "password": PW})


def _follow(c: TestClient, r) -> str:  # type: ignore[no-untyped-def]
    return c.get(r.headers["location"].replace("../../", "/")).text


def _sections(html: str) -> list[tuple[str, str]]:
    """(atrybuty, tytuł) sekcji ``<details>`` kont Garmina, w kolejności osób."""
    return re.findall(r"<details([^>]*)>\s*<summary>(Konto Garmin|Zapis ważeń do Garmina)</summary>", html)


def _opened(html: str) -> list[str]:
    return [title for attrs, title in _sections(html) if " open" in attrs]


def test_initial_section_has_closed_login_form(tmp_path: Path, fake: FakeWriteClient) -> None:
    html = _client(tmp_path, fake).get("/profile").text
    assert [t for _, t in _sections(html)].count("Zapis ważeń do Garmina") == 2
    assert _opened(html) == []
    assert 'action="garmin-zapis/1/login"' in html and 'name="password"' in html
    assert "Hasło nie jest zapisywane" in html
    assert 'action="garmin-zapis/1/mfa"' not in html


def test_login_redirects_pushes_in_background_and_shows_state(tmp_path: Path, fake: FakeWriteClient) -> None:
    c = _client(tmp_path, fake)
    _store(tmp_path).add_body_measurements(1, [body(NOW - DAY), body(NOW - 2 * DAY)])
    r = _login(c)
    assert r.status_code == 303 and r.headers["location"] == "../../profile?garmin=w_ok&p=1"
    assert len(fake.uploads) == 2
    html = _follow(c, r)
    assert _opened(html) == ["Zapis ważeń do Garmina"]
    assert 'Wysłane ważenia: <span class="dz-num">2</span>' in html
    assert 'czekające: <span class="dz-num">0</span>' in html and "ostatnia wysyłka:" in html
    assert 'action="garmin-zapis/1/wyslij"' in html and 'action="garmin-zapis/1/odlacz"' in html
    assert 'action="garmin-zapis/1/login"' not in html


def test_mfa_flow(tmp_path: Path, fake: FakeWriteClient) -> None:
    c = _client(tmp_path, fake)
    fake.mfa = True
    r = _login(c)
    assert r.headers["location"] == "../../profile?garmin=w_mfa&p=1"
    html = c.get("/profile").text  # MFA w toku otwiera sekcję także bez banera
    assert _opened(html) == ["Zapis ważeń do Garmina"] and 'action="garmin-zapis/1/mfa"' in html
    fake.resume_errors = [AuthFailed("x")]
    r = c.post("/garmin-zapis/1/mfa", data={"code": "000000"})
    assert r.headers["location"] == "../../profile?garmin=w_bad_code&p=1"
    assert 'action="garmin-zapis/1/mfa"' in _follow(c, r)
    r = c.post("/garmin-zapis/1/mfa", data={"code": "123456"})
    assert r.headers["location"] == "../../profile?garmin=w_ok&p=1"
    assert 'action="garmin-zapis/1/mfa"' not in _follow(c, r)
    assert _store(tmp_path).garmin_write_account(1) is not None


@pytest.mark.parametrize(
    ("error", "code", "text"),
    [
        (AuthFailed("x"), "w_bad_login", "Garmin odrzucił e-mail lub hasło"),
        (RateLimited("x"), "w_rate", "Garmin ogranicza liczbę prób"),
        (WriteError("x"), "w_error", "Nie udało się połączyć z Garminem"),
    ],
)
def test_login_failure_banner_opens_only_write_section(
    tmp_path: Path, fake: FakeWriteClient, error: Exception, code: str, text: str
) -> None:
    c = _client(tmp_path, fake)
    fake.login_errors = [error]
    r = _login(c)
    assert r.headers["location"] == f"../../profile?garmin={code}&p=1"
    html = _follow(c, r)
    assert html.count(text) == 1 and _opened(html) == ["Zapis ważeń do Garmina"]


def test_read_account_banner_does_not_open_write_section(tmp_path: Path, fake: FakeWriteClient) -> None:
    html = _client(tmp_path, fake).get("/profile?garmin=disconnected&p=1").text
    assert _opened(html) == ["Konto Garmin"]


def test_send_now_disconnect_and_relogin(tmp_path: Path, fake: FakeWriteClient) -> None:
    c = _client(tmp_path, fake)
    _login(c)
    _store(tmp_path).add_body_measurements(1, [body(NOW - DAY)])
    fake.upload_errors = [AuthFailed("GarminConnectAuthenticationError")]
    r = c.post("/garmin-zapis/1/wyslij")
    assert r.headers["location"] == "../../profile?garmin=w_sending&p=1"
    html = c.get("/profile").text
    assert _opened(html) == ["Zapis ważeń do Garmina"] and "Zaloguj się ponownie" in html
    assert 'action="garmin-zapis/1/login"' in html and 'action="garmin-zapis/1/wyslij"' not in html
    assert c.post("/garmin-zapis/1/wyslij").headers["location"] == "../../profile?garmin=w_relogin&p=1"
    r = c.post("/garmin-zapis/1/odlacz")
    assert r.headers["location"] == "../../profile?garmin=w_off&p=1"
    assert "Zapis do Garmina odłączony" in _follow(c, r)
    assert _store(tmp_path).garmin_write_account(1) is None
    r = c.post("/garmin-zapis/1/wyslij")
    assert r.headers["location"] == "../../profile?garmin=w_not_connected&p=1"


@pytest.mark.parametrize("action", ["login", "mfa", "wyslij", "odlacz"])
def test_unknown_person_is_404(tmp_path: Path, fake: FakeWriteClient, action: str) -> None:
    assert _client(tmp_path, fake).post(f"/garmin-zapis/3/{action}").status_code == 404
    assert fake.logins == []


def test_secrets_never_leak(tmp_path: Path, fake: FakeWriteClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    c = _client(tmp_path, fake)
    _store(tmp_path).add_body_measurements(1, [body(NOW - DAY)])
    fake.mfa = True
    seen: list[str] = []

    def step(path: str, data: dict[str, str] | None = None) -> None:
        r = c.post(path, data=data or {})
        seen.extend([r.headers["location"], r.text, _follow(c, r), c.get("/profile").text])

    fake.login_errors = [WriteError("ConnectionError")]
    step("/garmin-zapis/1/login", {"email": EMAIL, "password": PW})
    step("/garmin-zapis/1/login", {"email": EMAIL, "password": PW})
    fake.resume_errors = [AuthFailed("GarminConnectAuthenticationError")]
    step("/garmin-zapis/1/mfa", {"code": "000000"})
    fake.upload_errors = [RateLimited("GarminConnectTooManyRequestsError (http 429)")]
    step("/garmin-zapis/1/mfa", {"code": "123456"})
    fake.upload_errors = [AuthFailed("GarminConnectAuthenticationError (http 401)")]
    step("/garmin-zapis/1/wyslij")
    account = _store(tmp_path).garmin_write_account(1)
    assert account is not None and account.last_error is not None and "401" in account.last_error
    assert account.last_error in seen[-1]
    seen.extend([caplog.text, account.last_error])
    for secret in SECRETS:
        assert all(secret not in text for text in seen), secret
