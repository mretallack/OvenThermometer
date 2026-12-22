"""Tests for the temperature packet decoder."""

import pytest

from bfour_thermometer.protocol import PacketError, parse_temperatures


def packet(channels: list[int]) -> bytes:
    """Build a packet the way the base would send it."""
    out = bytearray(b"\x55\x00")
    for value in channels:
        out += value.to_bytes(2, "big")
    return bytes(out)


def test_single_channel():
    assert parse_temperatures(packet([255]), 1) == (25.5,)


def test_zero_and_high_values():
    # 0 and the highest reading the format allows, 600.0 C.
    assert parse_temperatures(packet([0, 6000]), 2) == (0.0, 600.0)


def test_missing_probe_is_none():
    assert parse_temperatures(packet([0xFFFF, 205]), 2) == (None, 20.5)


def test_extra_bytes_are_ignored():
    # The base may send a longer frame; only the configured channels matter.
    assert parse_temperatures(packet([205, 210, 300]), 2) == (20.5, 21.0)


def test_short_packet_is_rejected():
    with pytest.raises(PacketError):
        parse_temperatures(packet([205]), 2)


def test_wrong_header_is_rejected():
    bad = b"\x4d\x45" + (205).to_bytes(2, "big")
    with pytest.raises(PacketError):
        parse_temperatures(bad, 1)


def test_out_of_range_value_is_rejected():
    with pytest.raises(PacketError):
        parse_temperatures(packet([6001]), 1)


@pytest.mark.parametrize("channels", [0, 7, -1])
def test_channel_count_is_checked(channels):
    with pytest.raises(PacketError):
        parse_temperatures(packet([205]), channels)
