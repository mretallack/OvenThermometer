"""Load and check config.yaml."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from .protocol import MAX_CHANNELS, MAX_TARGET_C, MIN_CHANNELS, MIN_TARGET_C

LOGGER = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "mqtt": {
        "broker": "localhost",
        "port": 1883,
        "username": "",
        "password": "",
        "base_topic": "bfour",
        "discovery_prefix": "homeassistant",
    },
    "bluetooth": {
        "address": "",
        "channels": 1,
    },
    "device": {
        "id": "bfour_thermometer",
        "name": "Oven Thermometer",
        "manufacturer": "BFOUR",
        "model": "BF-30",
    },
    "cooking": {
        # Where the probe must reach for the base to sound its alarm.
        "target_c": 49,
        # Whether the base's alarm sound is on.
        "alarm_sound": True,
    },
    "display": {
        # The unit the base's screen shows. The bridge keeps its own reading
        # in Celsius either way; this only changes the screen and the unit
        # the base reads a target in.
        "celsius": True,
    },
    "poll_seconds": 30,
    "resolve_timeout": 20,
    "packet_timeout": 45,
}


class ConfigError(RuntimeError):
    """config.yaml is missing or cannot be used."""


def _merge(base: dict, override: dict) -> dict:
    """Recursive merge, with values from ``override`` winning."""
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(path: str | Path) -> dict:
    """Read config.yaml, fill in defaults, and check the important values."""
    path = Path(path)
    if not path.exists():
        raise ConfigError(
            f"{path} not found. Copy config.yaml.template to config.yaml and edit it."
        )
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must hold a mapping at the top level")

    config = _merge(DEFAULTS, raw)
    _validate(config)
    return config


def _validate(config: dict) -> None:
    channels = config["bluetooth"]["channels"]
    if not isinstance(channels, int) or not MIN_CHANNELS <= channels <= MAX_CHANNELS:
        raise ConfigError(
            f"bluetooth.channels must be a whole number from {MIN_CHANNELS} to {MAX_CHANNELS}"
        )
    if not config["mqtt"]["broker"]:
        raise ConfigError("mqtt.broker must be set")
    if not config["device"]["id"]:
        raise ConfigError("device.id must be set")
    if int(config["poll_seconds"]) < 5:
        raise ConfigError("poll_seconds must be at least 5")

    target = config["cooking"]["target_c"]
    if not isinstance(target, (int, float)) or not MIN_TARGET_C <= target <= MAX_TARGET_C:
        raise ConfigError(
            f"cooking.target_c must be a number from {MIN_TARGET_C} to {MAX_TARGET_C}"
        )

    if not isinstance(config["display"]["celsius"], bool):
        raise ConfigError("display.celsius must be true (C) or false (F)")


def has_address(config: dict) -> bool:
    return bool(str(config["bluetooth"].get("address") or "").strip())
