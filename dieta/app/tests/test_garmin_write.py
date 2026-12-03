"""Serwis zapisu ważeń do Garmina: fałszywy klient, zegar i ``sleep``; bez sieci. Dane syntetyczne."""

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
from garmin_write_fakes import DAY, EMAIL, NOW, PW, SECRETS, TOKENS, Clock, FakeWriteClient, body

from dieta.garmin_write import MFA_TTL_S, GarminWriteService, PushResult, relogin_pushed_key
from dieta.garmin_write_client import AuthFailed, RateLimited, Rejected, WriteError
from dieta.settings import Settings
from dieta.store import Store


class Sender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, str]] = []
        self.ok = True

    def __call__(self, service: str, title: str, message: str, path: str) -> bool:
        self.sent.append((service, title, message, path))
        return self.ok


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path, log_level="info", dev=True, person_1_name="Ala", person_2_name="Olek",
        push_notify="family",
    )  # fmt: skip


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


@pytest.fixture
def fake() -> FakeWriteClient:
    return FakeWriteClient()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def sender() -> Sender:
    return Sender()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def jobs() -> list[Callable[[], None]]:
    return []


@pytest.fixture
def svc(
    store: Store,
    settings: Settings,
    fake: FakeWriteClient,
    clock: Clock,
    sender: Sender,
    sleeps: list[float],
    jobs: list[Callable[[], None]],
) -> GarminWriteService:
    return GarminWriteService(
        store, settings, client=fake, now=clock, sleep=sleeps.append, sender=sender, spawn=jobs.append
    )


def _link(svc: GarminWriteService, pid: int = 1) -> None:
    assert svc.login(pid, f"  {EMAIL} ", PW) == "w_ok"


def _measure(store: Store, *offsets: int, pid: int = 1) -> None:
    store.add_body_measurements(pid, [body(NOW - o * DAY) for o in offsets])


def _status(store: Store, pid: int = 1) -> str:
    account = store.garmin_write_account(pid)
    assert account is not None
    return account.status


# --- logowanie -------------------------------------------------------------------------------------


def test_login_saves_tokens_only(svc: GarminWriteService, store: Store, fake: FakeWriteClient) -> None:
    _link(svc)
    account = store.garmin_write_account(1)
    assert account is not None
    assert (account.tokens_json, account.status, account.linked_ts) == (TOKENS, "linked", NOW)
    assert fake.logins == [(EMAIL, PW)]


@pytest.mark.parametrize(
    ("error", "code"),
    [(AuthFailed("a"), "w_bad_login"), (RateLimited("r"), "w_rate"), (WriteError("w"), "w_error")],
)
def test_login_errors(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, error: Exception, code: str
) -> None:
    fake.login_errors = [error]
    assert svc.login(1, EMAIL, PW) == code
    assert store.garmin_write_account(1) is None


def test_empty_credentials_skip_client(svc: GarminWriteService, fake: FakeWriteClient) -> None:
    assert svc.login(1, "  ", PW) == "w_bad_login"
    assert svc.login(1, EMAIL, "") == "w_bad_login"
    assert fake.logins == []


def test_mfa_bad_code_then_retry(svc: GarminWriteService, store: Store, fake: FakeWriteClient) -> None:
    fake.mfa = True
    assert svc.login(1, EMAIL, PW) == "w_mfa"
    assert svc.view(1).mfa and store.garmin_write_account(1) is None
    fake.resume_errors = [AuthFailed("a"), RateLimited("r"), WriteError("w")]
    assert svc.mfa(1, "000000") == "w_bad_code"
    assert svc.mfa(1, "000000") == "w_rate"
    assert svc.mfa(1, "000000") == "w_error"
    assert svc.mfa(1, " 123456 ") == "w_ok"
    assert fake.codes[-1] == "123456"
    assert _status(store) == "linked" and not svc.view(1).mfa
    assert svc.mfa(1, "123456") == "w_expired"


def test_mfa_state_expires(svc: GarminWriteService, fake: FakeWriteClient, clock: Clock) -> None:
    fake.mfa = True
    svc.login(1, EMAIL, PW)
    clock.t += MFA_TTL_S - 1
    assert svc.view(1).mfa
    clock.t += 2
    assert not svc.view(1).mfa
    assert svc.mfa(1, "123456") == "w_expired"
    assert fake.codes == []


def test_mfa_empty_code_is_bad_code(svc: GarminWriteService, fake: FakeWriteClient) -> None:
    fake.mfa = True
    svc.login(1, EMAIL, PW)
    assert svc.mfa(1, " ") == "w_bad_code"
    assert fake.codes == []


def test_disconnect_during_login_saves_nothing(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient
) -> None:
    fake.on_login = lambda: svc.disconnect(1)
    assert svc.login(1, EMAIL, PW) == "w_superseded"
    assert store.garmin_write_account(1) is None


# --- wysyłka ---------------------------------------------------------------------------------------


def test_push_sends_window_oldest_first_with_spacing_and_dedups(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, sleeps: list[float]
) -> None:
    _measure(store, 1, 95, 40, 89)
    store.add_body_measurements(1, [body(NOW - 2 * DAY, source="manual")])
    _link(svc)
    assert svc.push_pending(1) == PushResult("ok", 3)
    expected = [datetime.fromtimestamp(NOW - o * DAY).astimezone().isoformat() for o in (89, 40, 1)]
    assert [w for w, _ in fake.uploads] == expected
    assert fake.uploads[0][1] == {
        "weight": 80.0, "percent_fat": 20.0, "percent_hydration": 55.0, "bone_mass": 3.2,
        "muscle_mass": 60.5, "visceral_fat_rating": 8.0, "basal_met": 1750.0, "bmi": 24.5,
        "metabolic_age": 33.0,
    }  # fmt: skip
    assert sleeps == [10, 10]
    account = store.garmin_write_account(1)
    assert account is not None
    assert account.last_error is None and account.last_push_ts == NOW
    assert account.tokens_json == "SYNTH-GARMIN-TOKENS-3"
    assert svc.push_pending(1) == PushResult("ok", 0)
    assert len(fake.uploads) == 3 and len(fake.opened) == 1
    _measure(store, 0)
    assert svc.push_pending(1) == PushResult("ok", 1)
    assert fake.opened[-1] == "SYNTH-GARMIN-TOKENS-3"


def test_none_fields_stay_none(svc: GarminWriteService, store: Store, fake: FakeWriteClient) -> None:
    store.add_body_measurements(1, [type(body(NOW))(NOW, "zepp", weight_kg=70.0)])
    _link(svc)
    svc.push_pending(1)
    fields = fake.uploads[0][1]
    assert fields.pop("weight") == 70.0 and set(fields.values()) == {None}


def test_rate_limit_stops_and_resumes(svc: GarminWriteService, store: Store, fake: FakeWriteClient) -> None:
    _measure(store, 3, 2, 1)
    _link(svc)
    fake.upload_errors = [None, RateLimited("GarminConnectTooManyRequestsError (http 429)")]
    assert svc.push_pending(1) == PushResult("rate_limited", 1)
    account = store.garmin_write_account(1)
    assert account is not None
    assert account.status == "linked"
    assert account.last_error is not None and "429" in account.last_error
    assert account.tokens_json == "SYNTH-GARMIN-TOKENS-2"  # rotacja przy nieudanej wysyłce też zapisana
    assert svc.push_pending(1) == PushResult("ok", 2)
    account = store.garmin_write_account(1)
    assert account is not None and account.last_error is None
    assert len({w for w, _ in fake.uploads}) == 3


def test_rejected_measurement_does_not_block_queue(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient
) -> None:
    _measure(store, 3, 2, 1)
    _link(svc)
    fake.upload_errors = [Rejected("odrzucony plik"), None, None]
    assert svc.push_pending(1) == PushResult("error", 2)
    view = svc.view(1)
    assert view.status == "linked" and view.waiting == 1 and view.last_error is not None
    assert svc.push_pending(1) == PushResult("ok", 1)


def test_background_push_waits_for_running_one(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, jobs: list[Callable[[], None]]
) -> None:
    _measure(store, 1)
    _measure(store, 1, pid=2)
    _link(svc)
    _link(svc, pid=2)
    inside, release = threading.Event(), threading.Event()

    def block() -> None:
        inside.set()
        assert release.wait(5)

    fake.on_upload = block
    first = threading.Thread(target=svc.push_pending, args=(1,))
    first.start()
    assert inside.wait(5)
    svc.start_push(2)
    second = threading.Thread(target=jobs[-1])
    second.start()
    second.join(0.2)
    assert second.is_alive()  # czeka, zamiast zgubić wysyłkę
    release.set()
    first.join(5)
    second.join(5)
    assert svc.view(2).waiting == 0


def test_write_error_keeps_linked_and_retries(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient
) -> None:
    _measure(store, 1)
    _link(svc)
    fake.upload_errors = [WriteError("ConnectionError")]
    assert svc.push_pending(1) == PushResult("error", 0)
    assert _status(store) == "linked" and svc.view(1).last_error is not None
    assert svc.view(1).waiting == 1
    assert svc.push_pending(1) == PushResult("ok", 1)
    view = svc.view(1)
    assert (view.sent, view.waiting, view.last_error) == (1, 0, None)


def test_auth_failure_sets_relogin_and_pushes_once(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, sender: Sender
) -> None:
    _measure(store, 2, 1)
    _link(svc)
    fake.upload_errors = [AuthFailed("GarminConnectAuthenticationError")]
    svc.run_all()
    svc.run_all()
    assert _status(store) == "relogin"
    assert [m[2] for m in sender.sent] == ["Zaloguj ponownie zapis do Garmina — Ala"]
    assert len(fake.opened) == 1


def test_failed_notification_is_retried(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, sender: Sender
) -> None:
    _measure(store, 1)
    _link(svc)
    fake.upload_errors = [AuthFailed("x")]
    sender.ok = False
    svc.run_all()
    sender.ok = True
    svc.run_all()
    svc.run_all()
    assert len(sender.sent) == 2


def test_relogin_keeps_linked_ts_and_clears_flag(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, clock: Clock
) -> None:
    _measure(store, 1)
    _link(svc)
    fake.upload_errors = [AuthFailed("x")]
    svc.run_all()
    assert store.get_meta(relogin_pushed_key(1)) == "1"
    clock.t += 200 * DAY
    _link(svc)
    account = store.garmin_write_account(1)
    assert account is not None
    assert (account.status, account.linked_ts, account.last_error) == ("linked", NOW, None)
    assert not store.get_meta(relogin_pushed_key(1))
    assert svc.push_pending(1) == PushResult("ok", 1)


def test_disconnect_during_upload_writes_nothing_more(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient
) -> None:
    _measure(store, 3, 2, 1)
    _link(svc)
    fake.on_upload = lambda: svc.disconnect(1)
    assert svc.push_pending(1) == PushResult("not_connected", 0)
    assert store.garmin_write_account(1) is None and store.garmin_pushed_count(1) == 0
    assert len(fake.uploads) == 1


@pytest.mark.parametrize("error", [AuthFailed("a"), RateLimited("r")])
def test_disconnect_during_failing_upload_does_not_resurrect(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, error: Exception
) -> None:
    _measure(store, 1)
    _link(svc)
    fake.on_upload = lambda: svc.disconnect(1)
    fake.upload_errors = [error]
    assert svc.push_pending(1) == PushResult("not_connected", 0)
    assert store.garmin_write_account(1) is None


def test_disconnect_between_uploads_stops(
    store: Store, settings: Settings, fake: FakeWriteClient, clock: Clock
) -> None:
    svc = GarminWriteService(store, settings, client=fake, now=clock, sleep=lambda _: svc.disconnect(1))
    _measure(store, 2, 1)
    _link(svc)
    assert svc.push_pending(1) == PushResult("not_connected", 1)
    assert len(fake.uploads) == 1


def test_stop_interrupts_backfill(store: Store, settings: Settings, fake: FakeWriteClient) -> None:
    svc = GarminWriteService(store, settings, client=fake, now=Clock())
    _measure(store, 2, 1)
    _link(svc)
    fake.on_upload = svc.stop  # domyślny sleep czeka na zdarzenie stopu: wraca od razu
    assert svc.push_pending(1) == PushResult("stopped", 1)
    assert store.garmin_pushed_count(1) == 1


def test_only_one_run_at_a_time(svc: GarminWriteService, store: Store, fake: FakeWriteClient) -> None:
    _measure(store, 1)
    _link(svc)
    inner: list[object] = []

    def during() -> None:
        inner.extend([svc.push_pending(2), svc.send_now(1), svc.view(1).sending])

    fake.on_upload = during
    assert svc.push_pending(1) == PushResult("ok", 1)
    assert inner == [PushResult("busy"), "w_busy", True]
    assert not svc.view(1).sending


def test_send_now_codes(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, jobs: list[Callable[[], None]]
) -> None:
    assert svc.send_now(1) == "w_not_connected"
    _measure(store, 1)
    _link(svc)
    assert svc.send_now(1) == "w_sending"
    assert fake.uploads == []  # dopiero zadanie w tle
    jobs.pop()()
    assert len(fake.uploads) == 1
    store.set_garmin_write_result(
        1, expected_tokens="SYNTH-GARMIN-TOKENS-1", tokens="t", status="relogin", last_error=None
    )
    assert svc.send_now(1) == "w_relogin" and jobs == []


def test_background_relogin_notifies(
    svc: GarminWriteService,
    store: Store,
    fake: FakeWriteClient,
    sender: Sender,
    jobs: list[Callable[[], None]],
) -> None:
    _measure(store, 1)
    _link(svc)
    fake.upload_errors = [AuthFailed("x")]
    svc.start_push(1)
    jobs.pop()()
    assert len(sender.sent) == 1


def test_unexpected_errors_are_logged_by_type_and_do_not_block_other_person(
    svc: GarminWriteService,
    store: Store,
    fake: FakeWriteClient,
    jobs: list[Callable[[], None]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for pid in (1, 2):
        _measure(store, 1, pid=pid)
        _link(svc, pid)
    fake.upload_errors = [RuntimeError(PW)]
    svc.run_all()
    assert len(fake.uploads) == 1
    fake.upload_errors = [RuntimeError(PW)]
    svc.start_push(1)
    jobs.pop()()
    assert caplog.text.count("RuntimeError") == 2 and PW not in caplog.text
    assert not svc.view(1).sending


def test_default_spawn_runs_in_thread(store: Store, settings: Settings, fake: FakeWriteClient) -> None:
    import threading

    done = threading.Event()
    svc = GarminWriteService(store, settings, client=fake, now=Clock())
    _measure(store, 1)
    _link(svc)
    fake.on_upload = done.set
    svc.start_push(1)
    assert done.wait(5)


def test_secrets_never_in_logs_or_last_error(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _measure(store, 1)
    fake.mfa = True
    fake.login_errors = [WriteError("ConnectionError")]
    svc.login(1, EMAIL, PW)
    svc.login(1, EMAIL, PW)
    fake.resume_errors = [AuthFailed("GarminConnectAuthenticationError")]
    svc.mfa(1, "000000")
    svc.mfa(1, "123456")
    fake.upload_errors = [AuthFailed("GarminConnectAuthenticationError")]
    svc.run_all()
    account = store.garmin_write_account(1)
    assert account is not None and account.last_error is not None
    for secret in SECRETS:
        assert secret not in caplog.text and secret not in account.last_error
        assert secret not in repr(svc.view(1)) and secret not in repr(account)


def test_rejected_measurement_saves_rotated_tokens_at_once(
    store: Store, settings: Settings, fake: FakeWriteClient
) -> None:
    svc = GarminWriteService(store, settings, client=fake, now=Clock())
    _measure(store, 2, 1)
    _link(svc)
    fake.upload_errors = [Rejected("x")]
    svc._sleep = lambda _: svc.stop()  # zamknięcie w przerwie po odrzuceniu
    assert svc.push_pending(1) == PushResult("stopped", 0)
    account = store.garmin_write_account(1)
    assert account is not None and account.tokens_json == "SYNTH-GARMIN-TOKENS-1"


def test_unexpected_error_in_background_is_visible(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient
) -> None:
    _measure(store, 1)
    _link(svc)

    def boom() -> None:
        raise KeyError("SYNTH-GARMIN-TOKENS")

    fake.on_upload = boom
    svc.run_all()
    account = store.garmin_write_account(1)
    assert account is not None and account.last_error == "nieoczekiwany błąd (KeyError)"


def test_open_failure_is_recorded(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _measure(store, 1)
    _link(svc)

    def broken(tokens: str) -> None:
        raise WriteError("x")

    monkeypatch.setattr(fake, "open", broken)
    assert svc.push_pending(1) == PushResult("error", 0)
    account = store.garmin_write_account(1)
    assert account is not None and account.last_error is not None
    assert len(store.garmin_pending_weights(1, 0)) == 1


def test_disconnect_during_mfa_saves_nothing(
    svc: GarminWriteService, store: Store, fake: FakeWriteClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.mfa = True
    svc.login(1, EMAIL, PW)

    def resume(challenge: object, code: str) -> str:
        svc.disconnect(1)
        return TOKENS

    monkeypatch.setattr(fake, "resume", resume)
    assert svc.mfa(1, "123456") == "w_expired"
    assert store.garmin_write_account(1) is None
