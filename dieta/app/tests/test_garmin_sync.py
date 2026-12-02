"""Testy synchronizacji Garmin w tle: fałszywy ``http``, zegar i sender (bez sieci i sleep)."""

import asyncio
from pathlib import Path

import pytest
from test_garmin_service import KEY, Clock, FakeGarmin, summaries

from dieta import garmin_sync
from dieta.garmin_service import GarminService, Outcome, reconnect_pushed_key
from dieta.settings import Settings
from dieta.store import Store


class Sender:
    def __init__(self, results: list[bool] | None = None) -> None:
        self.sent: list[tuple[str, str, str, str]] = []
        self.results = results or []

    def __call__(self, service: str, title: str, message: str, path: str) -> bool:
        self.sent.append((service, title, message, path))
        return self.results.pop(0) if self.results else True


def _settings(tmp_path: Path, *, push_notify: str = "family") -> Settings:
    return Settings(
        data_dir=tmp_path,
        log_level="info",
        dev=True,
        person_1_name="Ala",
        person_2_name="Olek",
        push_notify=push_notify,
    )


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


@pytest.fixture
def fake() -> FakeGarmin:
    return FakeGarmin()


@pytest.fixture
def svc(store: Store, fake: FakeGarmin) -> GarminService:
    return GarminService(store, http=fake, now=Clock())


def _connect(svc: GarminService, fake: FakeGarmin, pid: int) -> None:
    fake.summary_res = [summaries([])]
    assert svc.connect(pid, KEY).code == "ok"


def _reconnect_state(store: Store, pid: int) -> None:
    store.set_garmin_status(pid, "reconnect", last_error="odrzucone uwierzytelnienie: http 401")


def test_sync_only_linked_accounts(
    store: Store, svc: GarminService, fake: FakeGarmin, tmp_path: Path
) -> None:
    _connect(svc, fake, 1)
    _connect(svc, fake, 2)
    _reconnect_state(store, 2)
    calls: list[int] = []
    original = svc.sync

    def spy(pid: int) -> Outcome:
        calls.append(pid)
        return original(pid)

    svc.sync = spy  # type: ignore[method-assign]
    results = garmin_sync.run_once(svc, store, _settings(tmp_path), Sender())
    assert calls == [1]
    assert results == {1: "ok"}


def test_push_once_per_key_loss(store: Store, svc: GarminService, fake: FakeGarmin, tmp_path: Path) -> None:
    _connect(svc, fake, 1)
    settings = _settings(tmp_path)
    sender = Sender()
    _reconnect_state(store, 1)
    garmin_sync.run_once(svc, store, settings, sender)
    garmin_sync.run_once(svc, store, settings, sender)
    assert len(sender.sent) == 1
    service, title, message, _path = sender.sent[0]
    assert (service, title) == ("family", "Dieta")
    assert message == "Odnów klucz Garmin — Ala"

    _connect(svc, fake, 1)  # ponowne połączenie czyści flagę
    _reconnect_state(store, 1)
    garmin_sync.run_once(svc, store, settings, sender)
    assert len(sender.sent) == 2


def test_failed_send_retries_next_run(
    store: Store, svc: GarminService, fake: FakeGarmin, tmp_path: Path
) -> None:
    _connect(svc, fake, 1)
    _reconnect_state(store, 1)
    sender = Sender([False, True])
    settings = _settings(tmp_path)
    garmin_sync.run_once(svc, store, settings, sender)
    assert not store.get_meta(reconnect_pushed_key(1))
    garmin_sync.run_once(svc, store, settings, sender)
    assert len(sender.sent) == 2
    assert store.get_meta(reconnect_pushed_key(1)) == "1"


def test_empty_push_notify_means_no_push(
    store: Store, svc: GarminService, fake: FakeGarmin, tmp_path: Path
) -> None:
    _connect(svc, fake, 1)
    _reconnect_state(store, 1)
    sender = Sender()
    garmin_sync.run_once(svc, store, _settings(tmp_path, push_notify=""), sender)
    assert sender.sent == []


def test_one_person_error_does_not_block_other(
    store: Store, svc: GarminService, fake: FakeGarmin, tmp_path: Path
) -> None:
    _connect(svc, fake, 1)
    _connect(svc, fake, 2)

    def boom(pid: int) -> Outcome:
        if pid == 1:
            raise RuntimeError("synth")
        return Outcome("ok", 0)

    svc.sync = boom  # type: ignore[method-assign]
    results = garmin_sync.run_once(svc, store, _settings(tmp_path), Sender())
    assert results == {2: "ok"}


def test_start_returns_cancellable_task(store: Store, svc: GarminService, tmp_path: Path) -> None:
    async def go() -> None:
        task = garmin_sync.start(svc, store, _settings(tmp_path))
        assert isinstance(task, asyncio.Task)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()

    asyncio.run(go())
