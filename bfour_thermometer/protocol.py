"""Decode temperature packets from the BFOUR "Grill BT5.0" base station.

The base sends 16-bit big-endian values in tenths of a degree Celsius.
The value 0xFFFF marks a channel with no probe fitted.

Packet layout, as seen on the BFOUR BT5.0 family:

    byte 0-1   header, always 0x55 0x00
    byte 2-3   channel 1, big-endian tenths of Celsius
    byte 4-5   channel 2
    ...

The layout and the 0x55 0x00 header follow the community work in
https://github.com/evilpig/ha-bfour-bt5
"""

from __future__ import annotations

HEADER = b"\x55\x00"
MISSING_PROBE = 0xFFFF
# 600.0 C. Above any cooking temperature, so anything higher is noise.
MAX_TENTHS = 6000
MIN_CHANNELS = 1
MAX_CHANNELS = 6


class PacketError(ValueError):
    """A Bluetooth notification that is not a usable temperature packet."""


def parse_temperatures(packet: bytes, channels: int) -> tuple[float | None, ...]:
    """Return one temperature per channel, or None where no probe is fitted.

    Raises PacketError when the packet is too short, carries the wrong
    header, or holds a value outside the supported range. Callers should
    drop such a packet and wait for the next one.
    """
    if not MIN_CHANNELS <= channels <= MAX_CHANNELS:
        raise PacketError(f"channels must be {MIN_CHANNELS}..{MAX_CHANNELS}, got {channels}")

    needed = 2 + 2 * channels
    if len(packet) < needed:
        raise PacketError(f"packet is {len(packet)} bytes, need {needed} for {channels} channels")

    if bytes(packet[:2]) != HEADER:
        raise PacketError(f"not a temperature packet: header {bytes(packet[:2]).hex()}")

    values: list[float | None] = []
    for index in range(channels):
        offset = 2 + 2 * index
        raw = int.from_bytes(packet[offset:offset + 2], "big")
        if raw == MISSING_PROBE:
            values.append(None)
        elif raw <= MAX_TENTHS:
            values.append(raw / 10.0)
        else:
            raise PacketError(f"channel {index + 1} value {raw} is out of range")

    return tuple(values)
