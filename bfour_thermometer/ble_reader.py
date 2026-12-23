"""Connect to the BFOUR base over Bluetooth LE and read one temperature packet.

The base keeps a single Bluetooth link at a time. So the bridge connects,
waits for one packet, then disconnects. That leaves the adapter free for
anything else on this machine between reads.
"""

from __future__ import annotations

import asyncio
import logging

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

from .protocol import PacketError, parse_temperatures

LOGGER = logging.getLogger(__name__)

# The "Grill BT5.0" service and its notification and write characteristics.
SERVICE_UUID = "0000ffb0-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ffb2-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ffb1-0000-1000-8000-00805f9b34fb"

# Name the base advertises under. Used by the discovery helper only.
DEVICE_NAME = "Grill BT5.0"


class ThermometerNotFound(RuntimeError):
    """The base did not show up in a Bluetooth scan."""


class ThermometerUnavailable(RuntimeError):
    """The base was found but no usable temperature arrived."""


class LinkDropped(ThermometerUnavailable):
    """The base closed the link before it sent a temperature.

    It does this now and then, more often just after the bridge has written a
    command. One more try usually gets a reading, so it is worth telling apart
    from a base that is simply not there.
    """


# Seconds to wait before a second attempt at a link that dropped.
RETRY_DELAY = 1.0

# Seconds between the commands of one run, so the base keeps up.
WRITE_GAP = 0.3

# Everything that means "the Bluetooth plumbing let this call down" rather than
# "the base said no".
#
# The base is reached through BlueZ, which talks over D-Bus. When that socket
# closes in the middle of a call, dbus-fast's reader comes back with a plain
# EOFError instead of a BleakError, and the socket errors beside it are just as
# plain. A caller cannot tell them apart from "no reading this time", so each
# one is translated into ThermometerUnavailable and left to the retry the
# bridge already does. Untranslated, one of them ends the whole run: the
# service is restarted by systemd a few seconds later, and if the socket is
# still bad, it dies again the moment it next scans.
TRANSPORT_ERRORS = (BleakError, OSError, EOFError)


def _characteristic(client, uuid: str):
    """Return one characteristic of the base's own service, or None."""
    for service in client.services:
        if str(service.uuid).lower() == SERVICE_UUID:
            for candidate in service.characteristics:
                if str(candidate.uuid).lower() == uuid:
                    return candidate
    return None


async def resolve(address: str, timeout: float = 20.0):
    """Find a connectable device for this address by scanning briefly.

    A scan that fails because the Bluetooth plumbing underneath it broke is
    reported the same way as a base that is not there: the caller retries.
    """
    try:
        device = await BleakScanner.find_device_by_address(address, timeout=timeout)
    except TRANSPORT_ERRORS as exc:
        raise ThermometerUnavailable(
            f"could not scan for {address} within {timeout:g}s: {exc!r}"
        ) from exc
    if device is None:
        raise ThermometerNotFound(f"no device advertising as {address} within {timeout:g}s")
    return device


async def read_once(
    address: str,
    channels: int,
    *,
    resolve_timeout: float = 20.0,
    packet_timeout: float = 45.0,
    device=None,
    attempts: int = 2,
) -> tuple[float | None, ...]:
    """Read one temperature packet from the base.

    Returns one temperature per channel in Celsius, with None where no
    probe is fitted. Raises ThermometerNotFound when the base is absent,
    and ThermometerUnavailable when it is present but silent.

    A link the base drops before sending anything is tried again, up to
    ``attempts`` times, because the base does that now and then straight
    after a connect.
    """
    if device is None:
        device = await resolve(address, resolve_timeout)

    last_error: ThermometerUnavailable | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return await _read_packet(device, address, channels, packet_timeout)
        except LinkDropped as exc:
            last_error = exc
            if attempt >= max(1, attempts):
                break
            LOGGER.debug("link dropped (%s); trying once more", exc)
            await asyncio.sleep(RETRY_DELAY)
    assert last_error is not None
    raise last_error


async def _read_packet(
    device,
    address: str,
    channels: int,
    packet_timeout: float,
) -> tuple[float | None, ...]:
    """Connect, wait for one packet, and disconnect again."""
    packet: bytearray | None = None
    received = asyncio.Event()
    dropped = False

    def on_notify(_characteristic, payload: bytearray) -> None:
        nonlocal packet
        try:
            parse_temperatures(bytes(payload), channels)
        except PacketError as exc:
            LOGGER.debug("ignoring packet from %s: %s", address, exc)
            return
        packet = payload
        received.set()

    def on_disconnect(_client) -> None:
        nonlocal dropped
        dropped = True
        received.set()

    client = BleakClient(device, disconnected_callback=on_disconnect)
    try:
        await client.connect()
    except TRANSPORT_ERRORS as exc:
        raise ThermometerUnavailable(f"could not connect to {address}: {exc!r}") from exc

    try:
        characteristic = _characteristic(client, NOTIFY_UUID)
        if characteristic is None:
            raise ThermometerUnavailable(
                f"{address} does not offer the expected {SERVICE_UUID} / {NOTIFY_UUID} service"
            )

        await client.start_notify(characteristic, on_notify)
        try:
            await asyncio.wait_for(received.wait(), timeout=packet_timeout)
        except asyncio.TimeoutError as exc:
            raise ThermometerUnavailable(
                f"no temperature packet from {address} within {packet_timeout:g}s"
            ) from exc

        if packet is None:
            if dropped:
                raise LinkDropped(f"{address} disconnected before a packet arrived")
            raise ThermometerUnavailable(f"{address} sent nothing before the wait ended")
        return parse_temperatures(bytes(packet), channels)
    except ThermometerUnavailable:
        # Already says what went wrong, including LinkDropped, which the
        # caller retries.
        raise
    except TRANSPORT_ERRORS as exc:
        raise ThermometerUnavailable(
            f"lost the link to {address} before a packet arrived: {exc!r}"
        ) from exc
    finally:
        try:
            await client.disconnect()
        except TRANSPORT_ERRORS:
            LOGGER.debug("disconnect from %s failed", address, exc_info=True)


async def write_command(
    address: str,
    payload: bytes | list[bytes],
    *,
    resolve_timeout: float = 20.0,
    device=None,
    gap: float = WRITE_GAP,
) -> None:
    """Send one command, or a short run of them, then disconnect.

    The base holds one link at a time, so this connects, writes, and lets go
    again, the same way a read does. A run of commands shares one link,
    because the base's settings belong together: its screen unit decides how
    it reads the target that follows.
    """
    payloads = [bytes(payload)] if isinstance(payload, (bytes, bytearray)) else [
        bytes(item) for item in payload
    ]
    if device is None:
        device = await resolve(address, resolve_timeout)

    client = BleakClient(device, timeout=resolve_timeout)
    try:
        await client.connect()
    except TRANSPORT_ERRORS as exc:
        raise ThermometerUnavailable(f"could not connect to {address}: {exc!r}") from exc

    try:
        characteristic = _characteristic(client, WRITE_UUID)
        if characteristic is None:
            raise ThermometerUnavailable(
                f"{address} does not offer the expected {SERVICE_UUID} / {WRITE_UUID} service"
            )
        for index, chunk in enumerate(payloads):
            if index:
                await asyncio.sleep(gap)
            await client.write_gatt_char(characteristic, chunk, response=True)
            LOGGER.info("sent %s to %s", chunk.hex(" "), address)
    except ThermometerUnavailable:
        raise
    except TRANSPORT_ERRORS as exc:
        raise ThermometerUnavailable(
            f"lost the link to {address} while writing a command: {exc!r}"
        ) from exc
    finally:
        try:
            await client.disconnect()
        except TRANSPORT_ERRORS:
            LOGGER.debug("disconnect from %s failed", address, exc_info=True)


async def discover(timeout: float = 10.0) -> list[dict]:
    """Scan briefly and return nearby Bluetooth LE devices, strongest first."""
    found: dict[str, dict] = {}

    def on_detect(device, advertisement) -> None:
        found[device.address] = {
            "address": device.address,
            "name": device.name or advertisement.local_name or "",
            "rssi": advertisement.rssi,
        }

    scanner = BleakScanner(detection_callback=on_detect)
    await scanner.start()
    try:
        await asyncio.sleep(timeout)
    finally:
        await scanner.stop()

    return sorted(found.values(), key=lambda item: -(item["rssi"] or -999))
