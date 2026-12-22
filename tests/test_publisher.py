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


def test_one_channel_one_config():
    payloads = build_discovery_payloads(BASE)
    assert len(payloads) == 1

    topic, body = payloads[0]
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
    payloads = build_discovery_payloads(config)
    assert [topic.rsplit("/", 2)[1] for topic, _ in payloads] == [
        "bfour_thermometer_ch1",
        "bfour_thermometer_ch2",
        "bfour_thermometer_ch3",
    ]
    assert [json.loads(body)["name"] for _, body in payloads] == [
        "Probe 1",
        "Probe 2",
        "Probe 3",
    ]
    # Only the first sensor carries the shared attributes topic.
    assert "json_attributes_topic" in json.loads(payloads[0][1])
    assert "json_attributes_topic" not in json.loads(payloads[1][1])


def test_device_block_holds_the_mac():
    payload = json.loads(build_discovery_payloads(BASE)[0][1])
    assert payload["device"]["connections"] == [["mac", "AA:BB:CC:DD:EE:FF"]]


def test_expire_after_follows_the_poll_interval():
    config = json.loads(json.dumps(BASE))
    config["poll_seconds"] = 60
    payload = json.loads(build_discovery_payloads(config)[0][1])
    assert payload["expire_after"] == 180
