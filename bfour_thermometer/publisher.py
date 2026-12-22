"""Publish temperatures to MQTT, with Home Assistant auto-discovery.

Topics, all under the configured base topic:

    <base>/<device_id>/ch<n>/state     one temperature per probe channel
    <base>/<device_id>/attributes      JSON with every channel and a timestamp
    <base>/<device_id>/availability    online / offline, retained, also the LWT

Home Assistant discovery configs go to
    <discovery_prefix>/sensor/<device_id>_ch<n>/config
so the sensors appear by themselves, with no YAML in Home Assistant.
"""

from __future__ import annotations

import json
import logging

import paho.mqtt.client as mqtt

from . import __version__

LOGGER = logging.getLogger(__name__)


def build_discovery_payloads(config: dict) -> list[tuple[str, str]]:
    """Return (topic, json) pairs for Home Assistant auto-discovery.

    Pure function: no broker, no state, so it can be tested directly.
    """
    mqtt_cfg = config["mqtt"]
    device_cfg = config["device"]
    base_topic = mqtt_cfg["base_topic"]
    discovery_prefix = mqtt_cfg.get("discovery_prefix", "homeassistant")
    device_id = device_cfg["id"]
    channels = int(config["bluetooth"]["channels"])
    poll_seconds = int(config.get("poll_seconds", 30))

    state_topic = f"{base_topic}/{device_id}/ch{{n}}/state"
    attributes_topic = f"{base_topic}/{device_id}/attributes"
    availability_topic = f"{base_topic}/{device_id}/availability"

    device = {
        "identifiers": [device_id],
        "name": device_cfg.get("name", device_id),
        "manufacturer": device_cfg.get("manufacturer", "BFOUR"),
        "model": device_cfg.get("model", "BF-30"),
    }
    address = config["bluetooth"].get("address")
    if address:
        device["connections"] = [["mac", address]]

    origin = {
        "name": "bfour-thermometer",
        "sw_version": __version__,
        "url": "https://github.com/evilpig/ha-bfour-bt5",
    }

    # Expire a reading if two polls in a row produce nothing, so Home
    # Assistant shows the probe as unavailable instead of stale.
    expire_after = max(60, poll_seconds * 3)

    payloads: list[tuple[str, str]] = []
    for index in range(channels):
        payload = {
            "name": f"Probe {index + 1}" if channels > 1 else None,
            "unique_id": f"{device_id}_ch{index + 1}",
            "state_topic": state_topic.format(n=index + 1),
            "availability_topic": availability_topic,
            "device_class": "temperature",
            "unit_of_measurement": "\u00b0C",
            "state_class": "measurement",
            "expire_after": expire_after,
            "device": device,
            "origin": origin,
        }
        if index == 0:
            payload["json_attributes_topic"] = attributes_topic
        topic = f"{discovery_prefix}/sensor/{device_id}_ch{index + 1}/config"
        payloads.append((topic, json.dumps(payload)))
    return payloads


class Publisher:
    """Thin wrapper over a paho MQTT client."""

    def __init__(self, config: dict):
        mqtt_cfg = config["mqtt"]
        self.config = config
        self.base_topic = mqtt_cfg["base_topic"]
        self.device_id = config["device"]["id"]
        self.availability_topic = f"{self.base_topic}/{self.device_id}/availability"
        self.attributes_topic = f"{self.base_topic}/{self.device_id}/attributes"

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"bfour-{self.device_id}",
        )
        if mqtt_cfg.get("username"):
            self.client.username_pw_set(mqtt_cfg["username"], mqtt_cfg.get("password") or None)
        # If the process dies, Home Assistant learns the bridge is gone.
        self.client.will_set(self.availability_topic, "offline", qos=1, retain=True)

        self.broker = mqtt_cfg["broker"]
        self.port = int(mqtt_cfg.get("port", 1883))

    def connect(self) -> None:
        self.client.connect(self.broker, self.port, keepalive=60)
        self.client.loop_start()
        for topic, payload in build_discovery_payloads(self.config):
            self.client.publish(topic, payload, qos=1, retain=True)
        self.client.publish(self.availability_topic, "online", qos=1, retain=True)
        LOGGER.info("connected to %s:%s and published discovery", self.broker, self.port)

    def publish_readings(self, temperatures: tuple[float | None, ...], timestamp: str) -> None:
        """Publish one temperature per channel, then the combined JSON."""
        for index, value in enumerate(temperatures):
            topic = f"{self.base_topic}/{self.device_id}/ch{index + 1}/state"
            if value is None:
                # No probe on this channel: clear the retained value.
                self.client.publish(topic, None, qos=1, retain=True)
            else:
                self.client.publish(topic, f"{value:.1f}", qos=1, retain=True)

        attributes = {
            "updated": timestamp,
            **{
                f"channel_{index + 1}": value
                for index, value in enumerate(temperatures)
            },
        }
        self.client.publish(self.attributes_topic, json.dumps(attributes), qos=1, retain=True)

    def publish_offline(self) -> None:
        self.client.publish(self.availability_topic, "offline", qos=1, retain=True)

    def close(self) -> None:
        try:
            self.client.publish(self.availability_topic, "offline", qos=1, retain=True)
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:  # noqa: BLE001 - shutdown must never raise
            LOGGER.debug("error while closing MQTT client", exc_info=True)
