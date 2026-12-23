"""Tests for the commands written back to the base."""

import pytest

from bfour_thermometer.protocol import (
    CommandError,
    encode_alarm_sound,
    encode_keepalive,
    encode_target,
    encode_unit,
)


def test_celsius_and_fahrenheit():
    assert encode_unit(True) == bytes([0x55, 0x01, 0x01])
    assert encode_unit(False) == bytes([0x55, 0x01, 0x00])
    # Celsius is what the base sends, so it is the default.
    assert encode_unit() == bytes([0x55, 0x01, 0x01])


def test_target_on_probe_one():
    # 49 C, the common oven setting: 0x31 big-endian.
    assert encode_target(1, 49) == bytes([0x55, 0x02, 0x01, 0x00, 0x31])


def test_target_on_a_later_probe():
    assert encode_target(2, 100) == bytes([0x55, 0x02, 0x02, 0x00, 0x64])


def test_target_is_whole_degrees():
    # The base only takes whole degrees, so 49.4 and 49.6 round apart.
    assert encode_target(1, 49.4) == encode_target(1, 49)
    assert encode_target(1, 49.6) == encode_target(1, 50)


def test_alarm_sound_is_flipped_because_the_base_stores_a_mute_flag():
    # Measured on the BF-30: while the display showed the alarm, 55 0f 00
    # made it sound and 55 0f 01 left it silent.
    assert encode_alarm_sound(True) == bytes([0x55, 0x0F, 0x00])
    assert encode_alarm_sound(False) == bytes([0x55, 0x0F, 0x01])
    # True is the plain meaning of "alarm sound", so it is the default.
    assert encode_alarm_sound() == bytes([0x55, 0x0F, 0x00])


def test_keepalive():
    assert encode_keepalive() == bytes([0x55, 0x04, 0x00])


@pytest.mark.parametrize("probe", [0, 7, -1])
def test_probe_number_is_checked(probe):
    with pytest.raises(CommandError):
        encode_target(probe, 49)


@pytest.mark.parametrize("target", [-1, 301, 1000])
def test_target_outside_the_supported_range_is_rejected(target):
    with pytest.raises(CommandError):
        encode_target(1, target)
