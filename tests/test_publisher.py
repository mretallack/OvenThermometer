"""Tests for the Home Assistant discovery payloads."""

import json

from bfour_thermometer.publisher import build_discovery_payloads

BASE = {
    "mqtt": {
        "broker": "localhost",
        "base_topic": "bfour",
        "discovery_prefix": "homeassistant",
    },
    "bluetooth": {"address": "AA:BB:CC:DD:EE:FF", "channels": 1},
    "device": {
        "id": "bfour_thermometer",
        "name": "Oven Thermometer",
        "manufacturer": "BFOUR",
        "model": "BF-30",
    },
    "poll_seconds": 30,
}


def by_component(payloads):
    """Group discovery payloads by the component in the topic."""
    grouped = {}
    for topic, body in payloads:
        grouped.setdefault(topic.split("/")[1], []).append((topic, body))
    return grouped


def test_one_channel_one_sensor():
    sensors = by_component(build_discovery_payloads(BASE))["sensor"]
    assert len(sensors) == 1

    topic, body = sensors[0]
    assert topic == "homeassistant/sensor/bfour_thermometer_ch1/config"

    payload = json.loads(body)
    assert payload["unique_id"] == "bfour_thermometer_ch1"
    assert payload["state_topic"] == "bfour/bfour_thermometer/ch1/state"
    assert payload["availability_topic"] == "bfour/bfour_thermometer/availability"
    assert payload["json_attributes_topic"] == "bfour/bfour_thermometer/attributes"
    assert payload["device_class"] == "temperature"
    assert payload["unit_of_measurement"] == "\u00b0C"
    assert payload["expire_after"] == 90
    # A single probe is just the device, so it needs no extra name.
    assert payload["name"] is None


def test_several_channels_are_named():
    config = json.loads(json.dumps(BASE))
    config["bluetooth"]["channels"] = 3
    sensors = by_component(build_discovery_payloads(config))["sensor"]
    assert [topic.rsplit("/", 2)[1] for topic, _ in sensors] == [
        "bfour_thermometer_ch1",
        "bfour_thermometer_ch2",
        "bfour_thermometer_ch3",
    ]
    assert [json.loads(body)["name"] for _, body in sensors] == [
        "Probe 1",
        "Probe 2",
        "Probe 3",
    ]
    # Only the first sensor carries the shared attributes topic.
    assert "json_attributes_topic" in json.loads(sensors[0][1])
    assert "json_attributes_topic" not in json.loads(sensors[1][1])


def test_device_block_holds_the_mac():
    payload = json.loads(build_discovery_payloads(BASE)[0][1])
    assert payload["device"]["connections"] == [["mac", "AA:BB:CC:DD:EE:FF"]]


def test_expire_after_follows_the_poll_interval():
    config = json.loads(json.dumps(BASE))
    config["poll_seconds"] = 60
    payload = json.loads(by_component(build_discovery_payloads(config))["sensor"][0][1])
    assert payload["expire_after"] == 180


def test_the_target_is_a_number_entity():
    topic, body = by_component(build_discovery_payloads(BASE))["number"][0]
    assert topic == "homeassistant/number/bfour_thermometer_target/config"
    payload = json.loads(body)
    assert payload["name"] == "Target temperature"
    assert payload["unique_id"] == "bfour_thermometer_target"
    assert payload["state_topic"] == "bfour/bfour_thermometer/target/state"
    assert payload["command_topic"] == "bfour/bfour_thermometer/target/set"
    assert payload["device_class"] == "temperature"
    assert payload["unit_of_measurement"] == "\u00b0C"
    assert (payload["min"], payload["max"], payload["step"]) == (0, 300, 1)
    # The base takes whole degrees, so a typed box beats a 0-300 slider.
    assert payload["mode"] == "box"


def test_the_alarm_is_a_switch():
    topic, body = by_component(build_discovery_payloads(BASE))["switch"][0]
    assert topic == "homeassistant/switch/bfour_thermometer_alarm/config"
    payload = json.loads(body)
    assert payload["name"] == "Alarm sound"
    assert payload["state_topic"] == "bfour/bfour_thermometer/alarm/state"
    assert payload["command_topic"] == "bfour/bfour_thermometer/alarm/set"
    assert payload["payload_on"] == "ON"
    assert payload["payload_off"] == "OFF"


def test_target_reached_is_a_binary_sensor():
    topic, body = by_component(build_discovery_payloads(BASE))["binary_sensor"][0]
    assert topic == "homeassistant/binary_sensor/bfour_thermometer_target_reached/config"
    payload = json.loads(body)
    assert payload["name"] == "Target reached"
    assert payload["state_topic"] == "bfour/bfour_thermometer/target_reached/state"
    # It has a command topic only if Home Assistant can set it, which it cannot.
    assert "command_topic" not in payload


def test_the_settings_entities_do_not_expire():
    # A target is a setting, not a reading, so it must not time out.
    for component in ("number", "switch", "binary_sensor"):
        payload = json.loads(by_component(build_discovery_payloads(BASE))[component][0][1])
        assert "expire_after" not in payload
        assert payload["availability_topic"] == "bfour/bfour_thermometer/availability"


def test_every_entity_belongs_to_one_device():
    identifiers = {
        json.loads(body)["device"]["identifiers"][0]
        for _, body in build_discovery_payloads(BASE)
    }
    assert identifiers == {"bfour_thermometer"}


def test_the_display_unit_is_a_select():
    topic, body = by_component(build_discovery_payloads(BASE))["select"][0]
    assert topic == "homeassistant/select/bfour_thermometer_display_unit/config"
    payload = json.loads(body)
    assert payload["name"] == "Display unit"
    assert payload["state_topic"] == "bfour/bfour_thermometer/unit/state"
    assert payload["command_topic"] == "bfour/bfour_thermometer/unit/set"
    assert payload["options"] == ["C", "F"]


class RecordingClient:
    """Stands in for paho's client, so publishing can be checked."""

    def __init__(self):
        self.published = []

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))


def test_the_bridge_announces_it_can_read_again():
    from bfour_thermometer.publisher import Publisher

    publisher = Publisher(BASE)
    publisher.client = RecordingClient()
    publisher.publish_online()
    # Retained, so Home Assistant sees it whenever it next looks.
    assert publisher.client.published == [
        ("bfour/bfour_thermometer/availability", "online", 1, True)
    ]
    publisher.publish_offline()
    assert publisher.client.published[-1] == (
        "bfour/bfour_thermometer/availability",
        "offline",
        1,
        True,
    )
