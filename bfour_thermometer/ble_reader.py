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


def _characteristic(client, uuid: str):
    """Return one characteristic of the base's own service, or None."""
    for service in client.services:
        if str(service.uuid).lower() == SERVICE_UUID:
            for candidate in service.characteristics:
                if str(candidate.uuid).lower() == uuid:
                    return candidate
    return None


async def resolve(address: str, timeout: float = 20.0):
    """Find a connectable device for this address by scanning briefly."""
    device = await BleakScanner.find_device_by_address(address, timeout=timeout)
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
) -> tuple[float | None, ...]:
    """Read one temperature packet from the base.

    Returns one temperature per channel in Celsius, with None where no
    probe is fitted. Raises ThermometerNotFound when the base is absent,
    and ThermometerUnavailable when it is present but silent.
    """
    if device is None:
        device = await resolve(address, resolve_timeout)

    packet: bytearray | None = None
    received = asyncio.Event()

    def on_notify(_characteristic, payload: bytearray) -> None:
        nonlocal packet
        try:
            parse_temperatures(bytes(payload), channels)
        except PacketError as exc:
            LOGGER.debug("ignoring packet from %s: %s", address, exc)
            return
        packet = payload
        received.set()

    client = BleakClient(device, disconnected_callback=lambda _c: received.set())
    try:
        await client.connect()
    except (BleakError, OSError, asyncio.TimeoutError) as exc:
        raise ThermometerUnavailable(f"could not connect to {address}: {exc}") from exc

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
            raise ThermometerUnavailable(f"{address} disconnected before a packet arrived")
        return parse_temperatures(bytes(packet), channels)
    finally:
        try:
            await client.disconnect()
        except (BleakError, OSError):
            LOGGER.debug("disconnect from %s failed", address, exc_info=True)


async def write_command(
    address: str,
    payload: bytes,
    *,
    resolve_timeout: float = 20.0,
    device=None,
) -> None:
    """Send one command to the base, then disconnect.

    The base holds one link at a time, so this connects, writes, and lets go
    again, the same way a read does.
    """
    if device is None:
        device = await resolve(address, resolve_timeout)

    client = BleakClient(device, timeout=resolve_timeout)
    try:
        await client.connect()
    except (BleakError, OSError, asyncio.TimeoutError) as exc:
        raise ThermometerUnavailable(f"could not connect to {address}: {exc}") from exc

    try:
        characteristic = _characteristic(client, WRITE_UUID)
        if characteristic is None:
            raise ThermometerUnavailable(
                f"{address} does not offer the expected {SERVICE_UUID} / {WRITE_UUID} service"
            )
        await client.write_gatt_char(characteristic, payload, response=True)
        LOGGER.info("sent %s to %s", payload.hex(" "), address)
    finally:
        try:
            await client.disconnect()
        except (BleakError, OSError):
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
