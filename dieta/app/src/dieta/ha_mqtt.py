"""Encja „Ostatni udany import” Garmin przez MQTT Discovery (wzorzec Weight Sync, bez przycisku).

Wymaga brokera MQTT z Supervisora (``services: mqtt:want``). ``build_*`` czyta tylko bazę; publikacja
co ``REFRESH_S`` wysyła wyłącznie zmiany.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import urllib.request
from collections.abc import Callable
from typing import Any

import aiomqtt

from .garmin_sync import LAST_ATTEMPT_KEY, LAST_ERROR_KEY, LAST_OK_KEY
from .store import Store

log = logging.getLogger(__name__)

NODE = "dieta"
DISCOVERY_PREFIX = "homeassistant"
AVAILABILITY_TOPIC = f"{NODE}/availability"
UNIQUE_ID = f"{NODE}_last_ok"
STATE_TOPIC = f"{NODE}/last_ok/state"
ATTRIBUTES_TOPIC = f"{NODE}/last_ok/attributes"
DISCOVERY_TOPIC = f"{DISCOVERY_PREFIX}/sensor/{UNIQUE_ID}/config"
SERVICE_URL = "http://supervisor/services/mqtt"
REFRESH_S = 30
RECONNECT_DELAY_S = 30
STATE_UNKNOWN = "None"  # HA MQTT: payload „None” = stan unknown


def discovery_config(version: str) -> dict[str, Any]:
    return {
        "unique_id": UNIQUE_ID,
        "default_entity_id": f"sensor.{UNIQUE_ID}",
        "name": "Ostatni udany import",
        "device_class": "timestamp",
        "state_topic": STATE_TOPIC,
        "json_attributes_topic": ATTRIBUTES_TOPIC,
        "availability_topic": AVAILABILITY_TOPIC,
        "device": {
            "identifiers": [NODE],
            "name": "Dieta",
            "manufacturer": "Dieta",
            "sw_version": version,
        },
    }


def build_snapshot(store: Store) -> tuple[str, dict[str, Any]]:
    """Stan (ISO czasu albo ``None``) i atrybuty z meta; pusty błąd = ``null``."""
    state = store.get_meta(LAST_OK_KEY)
    attributes = {
        "last_attempt": store.get_meta(LAST_ATTEMPT_KEY),
        "last_error": store.get_meta(LAST_ERROR_KEY) or None,
    }
    return (state if state is not None else STATE_UNKNOWN), attributes


def mqtt_service() -> dict[str, Any] | None:
    """Dane brokera od Supervisora (``services: mqtt``); ``None`` poza Supervisorem albo bez brokera."""
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        return None
    request = urllib.request.Request(SERVICE_URL, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response).get("data")
    except (OSError, ValueError, http.client.HTTPException) as exc:  # treść odpowiedzi ma hasło brokera
        log.warning("usługa MQTT niedostępna: %s", type(exc).__name__)
        return None
    return data if isinstance(data, dict) and data.get("host") else None


class Publisher:
    """Połączenie z brokerem w tle, z ponawianiem; tylko publikacja, bez komend."""

    def __init__(
        self,
        store: Store,
        *,
        version: str = "dev",
        service: Callable[[], dict[str, Any] | None] = mqtt_service,
    ) -> None:
        self._store = store
        self._version = version
        self._service = service
        self._client: aiomqtt.Client | None = None
        self._published: dict[str, str] = {}  # temat → ostatni payload

    async def publish_all(self, client: aiomqtt.Client) -> None:
        state, attributes = await asyncio.to_thread(build_snapshot, self._store)
        messages = [
            (
                DISCOVERY_TOPIC,
                json.dumps(discovery_config(self._version), ensure_ascii=False, sort_keys=True),
            ),
            (ATTRIBUTES_TOPIC, json.dumps(attributes, ensure_ascii=False)),
            (STATE_TOPIC, state),
        ]
        for name, payload in messages:
            if self._published.get(name) != payload:
                await client.publish(name, payload, retain=True)
                self._published[name] = payload

    async def _refresh(self, client: aiomqtt.Client) -> None:
        while True:
            try:
                await self.publish_all(client)
            except aiomqtt.MqttError as exc:
                log.warning("MQTT: publikacja nieudana (%s)", exc)
            except Exception as exc:  # noqa: BLE001 — pętla tła ma przeżyć; bez treści (tokeny w bazie)
                log.error("MQTT: nie zbudowano encji (%s)", type(exc).__name__)
            await asyncio.sleep(REFRESH_S)

    async def run(self) -> None:
        while True:
            params = await asyncio.to_thread(self._service)
            if params is None:
                await asyncio.sleep(RECONNECT_DELAY_S)
                continue
            try:
                async with aiomqtt.Client(
                    hostname=params["host"],
                    port=int(params.get("port") or 1883),
                    username=params.get("username"),
                    password=params.get("password"),
                    identifier="ha-dieta",
                    will=aiomqtt.Will(AVAILABILITY_TOPIC, "offline", retain=True),
                ) as client:
                    self._client = client
                    self._published.clear()  # po ponownym połączeniu wszystko od nowa
                    log.info("MQTT połączone")
                    await client.publish(AVAILABILITY_TOPIC, "online", retain=True)
                    await client.subscribe(AVAILABILITY_TOPIC)  # nasłuch, by wykryć rozłączenie
                    refresh = asyncio.create_task(self._refresh(client))
                    try:
                        async for _ in client.messages:
                            pass
                    finally:
                        refresh.cancel()
            except aiomqtt.MqttError as exc:
                log.warning("MQTT rozłączone (%s) — ponowna próba za %d s", exc, RECONNECT_DELAY_S)
                await asyncio.sleep(RECONNECT_DELAY_S)
            finally:
                self._client = None

    async def offline(self) -> None:
        if self._client is not None:
            try:
                await self._client.publish(AVAILABILITY_TOPIC, "offline", retain=True)
            except aiomqtt.MqttError as exc:
                log.warning("MQTT: nie ustawiono offline (%s)", exc)
