"""Publish temperatures to MQTT, with Home Assistant auto-discovery.

Topics, all under the configured base topic:

    <base>/<device_id>/ch<n>/state           one temperature per probe channel
    <base>/<device_id>/attributes            JSON with every channel and a timestamp
    <base>/<device_id>/target/state          cooking target, whole degrees Celsius
    <base>/<device_id>/target/set            Home Assistant sets the target here
    <base>/<device_id>/alarm/state           the base's alarm sound, ON or OFF
    <base>/<device_id>/alarm/set             Home Assistant turns the alarm here
    <base>/<device_id>/unit/state            the base screen's unit, C or F
    <base>/<device_id>/unit/set              Home Assistant sets the unit here
    <base>/<device_id>/target_reached/state  ON once a probe reaches the target
    <base>/<device_id>/availability          online / offline, retained, also the LWT

Home Assistant discovery configs go to
    <discovery_prefix>/<component>/<device_id>_<suffix>/config
so the entities appear by themselves, with no YAML in Home Assistant.

The target and the alarm sound live on the base, which never reports them
back. So the bridge writes them when Home Assistant asks, and republishes
what it wrote from its own record (see state.py).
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

    # The target the base cooks to, and the alarm sound it makes when it
    # gets there. Both are written to the base by the bridge.
    target = {
        "name": "Target temperature",
        "unique_id": f"{device_id}_target",
        "state_topic": f"{base_topic}/{device_id}/target/state",
        "command_topic": f"{base_topic}/{device_id}/target/set",
        "availability_topic": availability_topic,
        "device_class": "temperature",
        "unit_of_measurement": "\u00b0C",
        "min": 0,
        "max": 300,
        "step": 1,
        "mode": "box",
        "icon": "mdi:thermometer-check",
        "device": device,
        "origin": origin,
    }
    payloads.append(
        (f"{discovery_prefix}/number/{device_id}_target/config", json.dumps(target))
    )

    alarm = {
        "name": "Alarm sound",
        "unique_id": f"{device_id}_alarm",
        "state_topic": f"{base_topic}/{device_id}/alarm/state",
        "command_topic": f"{base_topic}/{device_id}/alarm/set",
        "availability_topic": availability_topic,
        "payload_on": "ON",
        "payload_off": "OFF",
        "state_on": "ON",
        "state_off": "OFF",
        "icon": "mdi:bell-ring-outline",
        "device": device,
        "origin": origin,
    }
    payloads.append(
        (f"{discovery_prefix}/switch/{device_id}_alarm/config", json.dumps(alarm))
    )

    # The unit the base's screen shows. It also decides how the base reads a
    # target written to it, so the bridge keeps the two in step.
    display_unit = {
        "name": "Display unit",
        "unique_id": f"{device_id}_display_unit",
        "state_topic": f"{base_topic}/{device_id}/unit/state",
        "command_topic": f"{base_topic}/{device_id}/unit/set",
        "options": ["C", "F"],
        "icon": "mdi:thermometer-lines",
        "entity_category": "config",
        "availability_topic": availability_topic,
        "device": device,
        "origin": origin,
    }
    payloads.append(
        (
            f"{discovery_prefix}/select/{device_id}_display_unit/config",
            json.dumps(display_unit),
        )
    )

    # ON while a probe is at or past the target, which is when the base's
    # own alarm sounds. Handy for a Home Assistant automation.
    reached = {
        "name": "Target reached",
        "unique_id": f"{device_id}_target_reached",
        "state_topic": f"{base_topic}/{device_id}/target_reached/state",
        "availability_topic": availability_topic,
        "payload_on": "ON",
        "payload_off": "OFF",
        "icon": "mdi:bell-alert",
        "device": device,
        "origin": origin,
    }
    payloads.append(
        (
            f"{discovery_prefix}/binary_sensor/{device_id}_target_reached/config",
            json.dumps(reached),
        )
    )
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
        self.target_state_topic = f"{self.base_topic}/{self.device_id}/target/state"
        self.alarm_state_topic = f"{self.base_topic}/{self.device_id}/alarm/state"
        self.unit_state_topic = f"{self.base_topic}/{self.device_id}/unit/state"
        self.target_reached_topic = f"{self.base_topic}/{self.device_id}/target_reached/state"

        # Home Assistant writes to these; the bridge listens.
        self.command_topics = {
            f"{self.base_topic}/{self.device_id}/target/set": "target",
            f"{self.base_topic}/{self.device_id}/alarm/set": "alarm",
            f"{self.base_topic}/{self.device_id}/unit/set": "unit",
        }
        self._command_callback = None
        # The settings the bridge last wrote to the base, if it knows them yet.
        self._settings: tuple[float, bool, bool] | None = None

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"bfour-{self.device_id}",
        )
        if mqtt_cfg.get("username"):
            self.client.username_pw_set(mqtt_cfg["username"], mqtt_cfg.get("password") or None)
        # If the process dies, Home Assistant learns the bridge is gone.
        self.client.will_set(self.availability_topic, "offline", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message

        self.broker = mqtt_cfg["broker"]
        self.port = int(mqtt_cfg.get("port", 1883))

    # -- connection ------------------------------------------------------

    def connect(self) -> None:
        self.client.connect(self.broker, self.port, keepalive=60)
        self.client.loop_start()

    def _on_connect(self, _client, _userdata, _flags, reason_code, _properties=None) -> None:
        """On every (re)connect: announce the entities and listen for commands."""
        if getattr(reason_code, "is_failure", reason_code != 0):
            LOGGER.error("broker refused the connection: %s", reason_code)
            return
        self.publish_discovery()
        self.publish_online()
        if self._settings is not None:
            self.publish_settings(*self._settings)
        for topic in self.command_topics:
            self.client.subscribe(topic, qos=1)
        LOGGER.info(
            "connected to %s:%s, published discovery, listening for commands",
            self.broker,
            self.port,
        )

    def publish_discovery(self) -> None:
        for topic, payload in build_discovery_payloads(self.config):
            self.client.publish(topic, payload, qos=1, retain=True)

    def subscribe_commands(self, callback) -> None:
        """Call ``callback(kind, payload)`` for commands Home Assistant sends.

        ``kind`` is "target" or "alarm". The callback runs on the MQTT
        network thread, so it must not block; hand the work to the event loop.
        """
        self._command_callback = callback
        if self.client.is_connected():
            for topic in self.command_topics:
                self.client.subscribe(topic, qos=1)

    def _on_message(self, _client, _userdata, message) -> None:
        kind = self.command_topics.get(message.topic)
        if kind is None or self._command_callback is None:
            return
        payload = message.payload.decode(errors="replace").strip()
        LOGGER.info("command from Home Assistant: %s = %r", kind, payload)
        try:
            self._command_callback(kind, payload)
        except Exception:  # noqa: BLE001 - a bad command must not kill the client
            LOGGER.exception("could not handle command %s = %r", kind, payload)

    # -- readings --------------------------------------------------------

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

    # -- cooking settings ------------------------------------------------

    def publish_target(self, target_c: float) -> None:
        """Report the target the bridge has written to the base."""
        self.client.publish(self.target_state_topic, f"{round(target_c):d}", qos=1, retain=True)

    def publish_alarm_sound(self, on: bool) -> None:
        self.client.publish(
            self.alarm_state_topic, "ON" if on else "OFF", qos=1, retain=True
        )

    def publish_unit(self, celsius: bool) -> None:
        """Report the unit the base's screen is set to."""
        self.client.publish(self.unit_state_topic, "C" if celsius else "F", qos=1, retain=True)

    def publish_target_reached(self, reached: bool) -> None:
        self.client.publish(
            self.target_reached_topic, "ON" if reached else "OFF", qos=1, retain=True
        )

    def set_settings(self, target_c: float, alarm_sound: bool, celsius: bool = True) -> None:
        """Publish the settings now, and again after every reconnect.

        Call this as soon as the loop knows what the base is set to, so the
        number, the switch and the unit all show real values.
        """
        self.publish_settings(target_c, alarm_sound, celsius)

    def publish_settings(
        self, target_c: float, alarm_sound: bool, celsius: bool = True
    ) -> None:
        """Publish every setting, as Home Assistant sees them."""
        self._settings = (target_c, alarm_sound, celsius)
        self.publish_target(target_c)
        self.publish_alarm_sound(alarm_sound)
        self.publish_unit(celsius)

    def publish_offline(self) -> None:
        self.client.publish(self.availability_topic, "offline", qos=1, retain=True)

    def publish_online(self) -> None:
        """Tell Home Assistant the base can be read again.

        The availability topic is also this client's last will, so a crash
        takes every entity unavailable on its own. This is the way back: the
        loop calls it once when a base that had gone quiet answers again.
        Without it the entities stay unavailable until the next reconnect,
        however well the readings are coming in.
        """
        self.client.publish(self.availability_topic, "online", qos=1, retain=True)

    def close(self) -> None:
        try:
            self.client.publish(self.availability_topic, "offline", qos=1, retain=True)
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:  # noqa: BLE001 - shutdown must never raise
            LOGGER.debug("error while closing MQTT client", exc_info=True)
