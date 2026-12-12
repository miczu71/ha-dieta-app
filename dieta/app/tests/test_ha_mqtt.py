"""Encja „Ostatni udany import” przez MQTT: fałszywy klient (bez brokera i sieci)."""

import asyncio
import json
from pathlib import Path

import pytest

from dieta import ha_mqtt
from dieta.garmin_sync import LAST_ATTEMPT_KEY, LAST_ERROR_KEY, LAST_OK_KEY
from dieta.store import Store

STATE_TOPIC = "dieta/last_ok/state"
ATTR_TOPIC = "dieta/last_ok/attributes"
DISCOVERY_TOPIC = "homeassistant/sensor/dieta_last_ok/config"


class FakeClient:
    def __init__(self) -> None:
        self.published: list[tuple[str, str, bool]] = []

    async def publish(self, topic: str, payload: str, retain: bool = False) -> None:
        self.published.append((topic, payload, retain))

    def payloads(self, topic: str) -> list[str]:
        return [p for t, p, _ in self.published if t == topic]


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


def _publish(store: Store, client: FakeClient) -> None:
    publisher = ha_mqtt.Publisher(store, service=lambda: None)
    asyncio.run(publisher.publish_all(client))  # type: ignore[arg-type]


def test_discovery_and_none_before_first_success(store: Store) -> None:
    client = FakeClient()
    _publish(store, client)
    config = json.loads(client.payloads(DISCOVERY_TOPIC)[0])
    assert config["unique_id"] == "dieta_last_ok"
    assert config["default_entity_id"] == "sensor.dieta_last_ok"
    assert config["name"] == "Ostatni udany import"
    assert config["device_class"] == "timestamp"
    assert config["state_topic"] == STATE_TOPIC
    assert config["json_attributes_topic"] == ATTR_TOPIC
    assert config["availability_topic"] == "dieta/availability"
    assert config["device"]["identifiers"] == ["dieta"]
    assert config["device"]["name"] == "Dieta"
    assert config["device"]["manufacturer"] == "Dieta"
    assert config["device"]["sw_version"]
    assert client.payloads(STATE_TOPIC) == ["None"]


def test_state_and_attributes_after_success(store: Store) -> None:
    store.set_meta(LAST_OK_KEY, "2026-12-12T10:00:00+00:00")
    store.set_meta(LAST_ATTEMPT_KEY, "2026-12-12T11:00:00+00:00")
    store.set_meta(LAST_ERROR_KEY, "osoba 1: error, osoba 2: reconnect")
    client = FakeClient()
    _publish(store, client)
    assert client.payloads(STATE_TOPIC) == ["2026-12-12T10:00:00+00:00"]
    assert json.loads(client.payloads(ATTR_TOPIC)[0]) == {
        "last_attempt": "2026-12-12T11:00:00+00:00",
        "last_error": "osoba 1: error, osoba 2: reconnect",
    }


def test_empty_error_is_null_attribute(store: Store) -> None:
    store.set_meta(LAST_OK_KEY, "2026-12-12T10:00:00+00:00")
    store.set_meta(LAST_ATTEMPT_KEY, "2026-12-12T10:00:00+00:00")
    store.set_meta(LAST_ERROR_KEY, "")
    client = FakeClient()
    _publish(store, client)
    assert json.loads(client.payloads(ATTR_TOPIC)[0])["last_error"] is None


def test_attributes_before_state_and_all_retained(store: Store) -> None:
    client = FakeClient()
    _publish(store, client)
    topics = [t for t, _, _ in client.published]
    assert topics.index(ATTR_TOPIC) < topics.index(STATE_TOPIC)
    assert all(retain for _, _, retain in client.published)


def test_unchanged_values_are_not_republished(store: Store) -> None:
    client = FakeClient()
    publisher = ha_mqtt.Publisher(store, service=lambda: None)
    asyncio.run(publisher.publish_all(client))  # type: ignore[arg-type]
    first = len(client.published)
    asyncio.run(publisher.publish_all(client))  # type: ignore[arg-type]
    assert len(client.published) == first
