"""Waga i skład ciała z encji add-onu Weight Sync → ``body_measurement`` + dzienna waga w ``weight``.

Czyta ostatnie ważenie każdej osoby przez API Core (Supervisor). Ważenia pominięte, gdy add-on nie
działał, zostają w Weight Sync — encje niosą tylko ostatnie.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import math
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .store import PERSON_IDS, WEIGHT_KG, BodyRow, Store

_log = logging.getLogger(__name__)

STATES_URL = "http://supervisor/core/api/states/"
TIMEOUT_S = 15
INTERVAL_S = 900
# pole BodyRow → klucz encji; ``muscle_pct`` to mimo nazwy masa mięśni w kg (encja ``muscle``)
_COMPOSITION = {
    "fat_pct": "fat",
    "muscle_pct": "muscle",
    "water_pct": "water",
    "bone_kg": "bone",
    "visceral": "visceral",
    "bmr_kcal": "bmr",
    "bmi": "bmi",
    "impedance": "impedance",
    "body_score": "body_score",
    "metabolic_age": "metabolic_age",
}

Fetch = Callable[[str], "dict[str, Any] | None"]


class ReadError(Exception):
    """Nieudany odczyt (inny niż brak encji): osoba czeka na następny przebieg.

    Częściowy wiersz zostałby na stałe, bo ``add_body_measurements`` nie nadpisuje.
    """


def fetch_state(entity_id: str) -> dict[str, Any] | None:
    """Stan encji z Core; ``None`` bez tokenu (tryb dev) albo bez encji."""
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        return None
    request = urllib.request.Request(STATES_URL + entity_id, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # osoba bez konta w Weight Sync
            return None
        raise ReadError(f"{entity_id}: HTTP {exc.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ReadError(f"{entity_id}: {type(exc).__name__}") from None
    return data if isinstance(data, dict) else None


def _timestamp(raw: object) -> int | None:
    try:
        return int(datetime.fromisoformat(str(raw)).timestamp())
    except ValueError:
        return None


def _value(fetch: Fetch, entity_id: str, ts: int) -> float | None:
    """Liczba z encji, o ile dotyczy ważenia ``ts``."""
    state = fetch(entity_id)
    if state is None or _timestamp((state.get("attributes") or {}).get("measured_at")) != ts:
        return None
    try:
        value = float(state.get("state", ""))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _latest(fetch: Fetch, person_id: int) -> BodyRow | None:
    prefix = f"sensor.weight_sync_p{person_id}_"
    # ``measured`` publikuje się po wartościach, więc czytany pierwszy gwarantuje ich komplet
    measured = fetch(prefix + "measured")
    ts = None if measured is None else _timestamp(measured.get("state"))
    if ts is None:
        return None
    weight = _value(fetch, prefix + "weight", ts)
    if weight is None or not WEIGHT_KG[0] <= weight <= WEIGHT_KG[1]:
        _log.warning("Weight Sync: osoba %s ma czas ważenia, ale wagi nie da się przyjąć", person_id)
        return None
    composition: dict[str, Any] = {
        column: _value(fetch, prefix + key, ts) for column, key in _COMPOSITION.items()
    }
    # źródło "zepp" jak w historii: to samo ważenie nie wejdzie drugi raz
    return BodyRow(ts=ts, source="zepp", weight_kg=weight, **composition)


def sync_once(store: Store, fetch: Fetch = fetch_state) -> int:
    """Zapisuje nowe ważenia obu osób; zwraca ich liczbę. Błąd jednej osoby nie zatrzymuje drugiej."""
    new = 0
    for person_id in PERSON_IDS:
        try:
            row = _latest(fetch, person_id)
            if row is None or row.weight_kg is None:
                continue
            added = store.add_body_measurements(person_id, [row])
            # także dla znanego pomiaru: dopisuje dzień, jeśli poprzedni zapis przerwał się w połowie
            store.add_weight_if_not_manual(person_id, datetime.fromtimestamp(row.ts).date(), row.weight_kg)
        except ReadError as exc:
            _log.warning("Weight Sync: %s", exc)
            continue
        except Exception:  # noqa: BLE001 — pętla tła ma przeżyć; token jest tylko w nagłówku
            _log.exception("import z Weight Sync nieudany (osoba %s)", person_id)
            continue
        if added:
            _log.info("Weight Sync: nowe ważenie, osoba %s", person_id)
            new += 1
    return new


async def _loop(store: Store) -> None:
    while True:
        await asyncio.to_thread(sync_once, store)
        await asyncio.sleep(INTERVAL_S)


def start(store: Store) -> asyncio.Task[None]:
    if not os.environ.get("SUPERVISOR_TOKEN"):
        _log.info("import z Weight Sync pominięty: brak SUPERVISOR_TOKEN (tryb dev)")
    return asyncio.create_task(_loop(store))
