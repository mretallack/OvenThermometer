"""Tests for reading the base, including its habit of dropping a new link."""

import asyncio

import pytest

from bfour_thermometer import ble_reader


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The retry delay is real seconds; tests do not need to wait."""
    monkeypatch.setattr(ble_reader, "RETRY_DELAY", 0)


def test_a_dropped_link_is_tried_again(monkeypatch):
    calls = []

    async def fake_read(device, address, channels, packet_timeout):
        calls.append(address)
        if len(calls) == 1:
            raise ble_reader.LinkDropped("disconnected before a packet arrived")
        return (21.0,)

    monkeypatch.setattr(ble_reader, "_read_packet", fake_read)
    result = asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))
    assert result == (21.0,)
    assert len(calls) == 2


def test_a_drop_that_keeps_happening_is_reported(monkeypatch):
    calls = []

    async def always_drops(device, address, channels, packet_timeout):
        calls.append(address)
        raise ble_reader.LinkDropped("disconnected before a packet arrived")

    monkeypatch.setattr(ble_reader, "_read_packet", always_drops)
    with pytest.raises(ble_reader.LinkDropped):
        asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))
    # Two attempts, then it gives up rather than looping.
    assert len(calls) == 2


def test_a_silent_base_is_not_tried_again(monkeypatch):
    calls = []

    async def no_packet(device, address, channels, packet_timeout):
        calls.append(address)
        raise ble_reader.ThermometerUnavailable("no temperature packet within 45s")

    monkeypatch.setattr(ble_reader, "_read_packet", no_packet)
    with pytest.raises(ble_reader.ThermometerUnavailable):
        asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))
    # Waiting the whole packet timeout twice would just double the delay.
    assert len(calls) == 1


def test_the_retry_count_can_be_turned_off(monkeypatch):
    calls = []

    async def drops(device, address, channels, packet_timeout):
        calls.append(address)
        raise ble_reader.LinkDropped("disconnected before a packet arrived")

    monkeypatch.setattr(ble_reader, "_read_packet", drops)
    with pytest.raises(ble_reader.LinkDropped):
        asyncio.run(
            ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object(), attempts=1)
        )
    assert len(calls) == 1


def test_a_link_drop_is_a_kind_of_unavailable():
    # main.py only has to catch ThermometerUnavailable for the loop to work.
    assert issubclass(ble_reader.LinkDropped, ble_reader.ThermometerUnavailable)
