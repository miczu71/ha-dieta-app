"""Synchronizacja Garmin w tle: co godzinę odświeża dni aktywności, a utratę klucza zgłasza jednym pushem."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from . import push
from .garmin_service import GarminService, reconnect_pushed_key
from .names import person_name
from .settings import Settings
from .store import PERSON_IDS, Store

log = logging.getLogger(__name__)

FIRST_DELAY_S = 5 * 60
INTERVAL_S = 3600
LAST_OK_KEY = "garmin_import_last_ok"
LAST_ATTEMPT_KEY = "garmin_import_last_attempt"
LAST_ERROR_KEY = "garmin_import_last_error"


def _record(store: Store, codes: dict[int, str]) -> None:
    """Zapisuje wynik przebiegu w meta; sukces = co najmniej jedno konto i każde z kodem ``ok``."""
    attempt = datetime.now(UTC).isoformat(timespec="seconds")
    store.set_meta(LAST_ATTEMPT_KEY, attempt)
    if not codes:
        store.set_meta(LAST_ERROR_KEY, "brak połączonych kont")
        return
    problems = [f"osoba {pid}: {code}" for pid, code in codes.items() if code != "ok"]
    if problems:
        store.set_meta(LAST_ERROR_KEY, ", ".join(problems))
        return
    store.set_meta(LAST_OK_KEY, attempt)
    store.set_meta(LAST_ERROR_KEY, "")


def run_once(
    service: GarminService,
    store: Store,
    settings: Settings,
    sender: push.Sender = push.send,
) -> dict[int, str]:
    """Jeden przebieg: sync kont ``linked``; kod wyniku na osobę; push raz na utratę klucza."""
    results: dict[int, str] = {}
    codes: dict[int, str] = {}  # kod każdego konta, także pominiętego i nieudanego
    for pid in PERSON_IDS:
        acc = store.garmin_account(pid)
        if acc is None:
            continue
        if acc.status == "linked":
            try:
                results[pid] = service.sync(pid).code
            except Exception as exc:  # noqa: BLE001 — jedna osoba nie blokuje drugiej; tylko typ w logu
                log.warning("garmin sync: osoba %s → %s", pid, type(exc).__name__)
                codes[pid] = type(exc).__name__
                continue
            codes[pid] = results[pid]
            if results[pid] not in ("ok", "reconnect"):
                log.warning("garmin sync: osoba %s → %s", pid, results[pid])
            acc = store.garmin_account(pid)
        else:
            codes[pid] = acc.status
        if acc is None or acc.status != "reconnect" or not settings.push_notify:
            continue
        message = f"Odnów klucz Garmin — {person_name(store, settings, pid)}"
        push.notify_once(store, settings, reconnect_pushed_key(pid), message, sender)
    _record(store, codes)
    return results


async def _loop(service: GarminService, store: Store, settings: Settings) -> None:
    await asyncio.sleep(FIRST_DELAY_S)
    while True:
        try:
            await asyncio.to_thread(run_once, service, store, settings)
        except Exception as exc:  # noqa: BLE001 — pętla tła ma przeżyć; logujemy tylko typ (bez kluczy)
            log.warning("sync Garmin zakończony błędem: %s", type(exc).__name__)
        await asyncio.sleep(INTERVAL_S)


def start(service: GarminService, store: Store, settings: Settings) -> asyncio.Task[None]:
    """Pętla tła; działa zawsze, sync dotyczy tylko istniejących kont."""
    return asyncio.create_task(_loop(service, store, settings))
