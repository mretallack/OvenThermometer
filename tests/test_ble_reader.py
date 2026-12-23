"""Tests for reading the base, including its habit of dropping a new link.

The Bluetooth plumbing under the base can also break on its own: BlueZ talks
over D-Bus, and that socket closing in the middle of a call comes back as a
plain EOFError. It has to leave as ThermometerUnavailable, or a single bad scan
ends the whole run.
"""

import asyncio

import pytest

from bfour_thermometer import ble_reader


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The retry delay is real seconds; tests do not need to wait."""
    monkeypatch.setattr(ble_reader, "RETRY_DELAY", 0)


def characteristic(uuid):
    return type("FakeCharacteristic", (), {"uuid": uuid})()


class FakeService:
    uuid = ble_reader.SERVICE_UUID
    characteristics = [
        characteristic(ble_reader.NOTIFY_UUID),
        characteristic(ble_reader.WRITE_UUID),
    ]


def fake_client(*, connect=None, notify=None, write=None, services=None, drops=False):
    """A stand-in BleakClient whose parts fail on demand.

    ``connect``, ``notify`` and ``write`` are the exception each step raises, if
    any. ``drops`` makes the base close the link instead of answering.
    """

    class FakeClient:
        def __init__(self, device, disconnected_callback=None, **kwargs):
            self.services = [FakeService()] if services is None else list(services)
            self._on_disconnect = disconnected_callback
            self.disconnected = False

        async def connect(self):
            if connect is not None:
                raise connect

        async def start_notify(self, characteristic, callback):
            if notify is not None:
                raise notify
            if drops and self._on_disconnect is not None:
                self._on_disconnect(self)

        async def write_gatt_char(self, characteristic, chunk, response=True):
            if write is not None:
                raise write

        async def disconnect(self):
            self.disconnected = True

    return FakeClient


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


# The Bluetooth plumbing itself, rather than the base. Each of these used to
# travel up as it was and take the whole bridge with it.


def test_a_scan_that_goes_wrong_is_reported_as_unavailable(monkeypatch):
    async def broken(address, timeout):
        raise EOFError("D-Bus socket closed")

    monkeypatch.setattr(ble_reader.BleakScanner, "find_device_by_address", broken)
    with pytest.raises(ble_reader.ThermometerUnavailable) as caught:
        asyncio.run(ble_reader.resolve("AA:BB:CC:DD:EE:FF", timeout=0.01))
    # The cause is kept, so the log says what actually broke.
    assert "EOFError" in str(caught.value)


def test_a_link_that_breaks_while_connecting_is_unavailable(monkeypatch):
    monkeypatch.setattr(
        ble_reader, "BleakClient", fake_client(connect=EOFError("D-Bus socket closed"))
    )
    with pytest.raises(ble_reader.ThermometerUnavailable) as caught:
        asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))
    assert "EOFError" in str(caught.value)


def test_a_link_that_breaks_after_connecting_is_unavailable(monkeypatch):
    monkeypatch.setattr(
        ble_reader, "BleakClient", fake_client(notify=EOFError("D-Bus socket closed"))
    )
    with pytest.raises(ble_reader.ThermometerUnavailable) as caught:
        asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))
    assert "lost the link" in str(caught.value)


def test_a_command_whose_link_breaks_is_unavailable(monkeypatch):
    monkeypatch.setattr(
        ble_reader, "BleakClient", fake_client(write=EOFError("D-Bus socket closed"))
    )
    with pytest.raises(ble_reader.ThermometerUnavailable) as caught:
        asyncio.run(
            ble_reader.write_command("AA:BB:CC:DD:EE:FF", b"\x55\x04\x00", device=object())
        )
    assert "lost the link" in str(caught.value)


def test_a_base_that_drops_the_link_is_still_retried(monkeypatch):
    # The wrapping must not turn a dropped link into a plain failure: a drop
    # is worth a second attempt, and main.py relies on that.
    monkeypatch.setattr(ble_reader, "BleakClient", fake_client(drops=True))
    with pytest.raises(ble_reader.LinkDropped):
        asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))


def test_a_base_without_the_service_keeps_its_own_message(monkeypatch):
    monkeypatch.setattr(ble_reader, "BleakClient", fake_client(services=[]))
    with pytest.raises(ble_reader.ThermometerUnavailable) as caught:
        asyncio.run(ble_reader.read_once("AA:BB:CC:DD:EE:FF", 1, device=object()))
    assert "does not offer" in str(caught.value)


def test_the_transport_errors_are_the_plain_ones():
    # The set the reader translates; EOFError is the one that was seen live.
    assert EOFError in ble_reader.TRANSPORT_ERRORS
    assert OSError in ble_reader.TRANSPORT_ERRORS
