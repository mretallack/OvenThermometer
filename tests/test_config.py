"""Tests for config loading."""

import pytest

from bfour_thermometer import config as config_module


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def test_defaults_fill_in_the_gaps(tmp_path):
    path = write(tmp_path, "bluetooth:\n  address: AA:BB:CC:DD:EE:FF\n")
    config = config_module.load_config(path)
    assert config["bluetooth"]["channels"] == 1
    assert config["mqtt"]["base_topic"] == "bfour"
    assert config["device"]["model"] == "BF-30"


def test_your_values_win(tmp_path):
    path = write(
        tmp_path,
        "mqtt:\n  broker: example.local\nbluetooth:\n  channels: 3\n"
        "device:\n  name: Kitchen Probe\n",
    )
    config = config_module.load_config(path)
    assert config["mqtt"]["broker"] == "example.local"
    assert config["bluetooth"]["channels"] == 3
    assert config["device"]["name"] == "Kitchen Probe"
    assert config["device"]["id"] == "bfour_thermometer"


def test_missing_file_says_what_to_do(tmp_path):
    with pytest.raises(config_module.ConfigError) as excinfo:
        config_module.load_config(tmp_path / "nope.yaml")
    assert "config.yaml.template" in str(excinfo.value)


@pytest.mark.parametrize("channels", [0, 7, "two"])
def test_bad_channel_count_is_rejected(tmp_path, channels):
    path = write(tmp_path, f"bluetooth:\n  channels: {channels}\n")
    with pytest.raises(config_module.ConfigError):
        config_module.load_config(path)


def test_short_poll_interval_is_rejected(tmp_path):
    path = write(tmp_path, "poll_seconds: 1\n")
    with pytest.raises(config_module.ConfigError):
        config_module.load_config(path)


def test_empty_address_is_reported(tmp_path):
    path = write(tmp_path, "bluetooth:\n  address: \"\"\n")
    assert config_module.has_address(config_module.load_config(path)) is False


def test_address_is_seen(tmp_path):
    path = write(tmp_path, "bluetooth:\n  address: AA:BB:CC:DD:EE:FF\n")
    assert config_module.has_address(config_module.load_config(path)) is True


def test_the_cooking_defaults_are_there(tmp_path):
    path = write(tmp_path, "bluetooth:\n  address: AA:BB:CC:DD:EE:FF\n")
    config = config_module.load_config(path)
    assert config["cooking"]["target_c"] == 49
    assert config["cooking"]["alarm_sound"] is True


def test_a_silly_target_is_rejected(tmp_path):
    path = write(tmp_path, "cooking:\n  target_c: 400\n")
    with pytest.raises(config_module.ConfigError) as excinfo:
        config_module.load_config(path)
    assert "cooking.target_c" in str(excinfo.value)


def test_the_screen_unit_defaults_to_celsius(tmp_path):
    path = write(tmp_path, "bluetooth:\n  address: AA:BB:CC:DD:EE:FF\n")
    assert config_module.load_config(path)["display"]["celsius"] is True


def test_a_silly_unit_is_rejected(tmp_path):
    path = write(tmp_path, "display:\n  celsius: maybe\n")
    with pytest.raises(config_module.ConfigError) as excinfo:
        config_module.load_config(path)
    assert "display.celsius" in str(excinfo.value)


def test_the_alarm_burst_defaults_are_there(tmp_path):
    path = write(tmp_path, "bluetooth:\n  address: AA:BB:CC:DD:EE:FF\n")
    cooking = config_module.load_config(path)["cooking"]
    assert cooking["alarm_beeps"] == 6
    assert cooking["alarm_beep_gap"] == 1.0
    assert cooking["alarm_repeat_seconds"] == 60


@pytest.mark.parametrize(
    "snip",
    [
        "cooking:\n  alarm_beeps: 0\n",
        "cooking:\n  alarm_beeps: 99\n",
        "cooking:\n  alarm_beep_gap: 0\n",
        "cooking:\n  alarm_repeat_seconds: -5\n",
        "cooking:\n  alarm_repeat_seconds: 99999\n",
    ],
)
def test_silly_alarm_timings_are_rejected(tmp_path, snip):
    with pytest.raises(config_module.ConfigError):
        config_module.load_config(write(tmp_path, snip))
