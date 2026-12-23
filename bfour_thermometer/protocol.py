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


class CommandError(ValueError):
    """A command that cannot be built for the base."""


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


# --- Commands the base accepts -------------------------------------------
#
# Written to service FFB0, characteristic FFB1. The base answers with the
# usual temperature notifications on FFB2.
#
#   55 01 01              display Celsius
#   55 01 00              display Fahrenheit
#   55 02 <probe> <hi> <lo>   cooking target, whole degrees Celsius
#   55 0f 00 / 55 0f 01   alarm audible / alarm muted
#                         (the base stores a mute flag, so this reads
#                          backwards next to the name of the setting)
#   55 04 00              keep-alive
#
# The layout follows https://github.com/wizbowes/BFour-ESPHome, tested on a
# BF-60. The BF-30 accepts the same commands.

COMMAND_PREFIX = 0x55
COMMAND_UNIT = 0x01
COMMAND_TARGET = 0x02
COMMAND_KEEPALIVE = 0x04
COMMAND_ALARM = 0x0F

# The base keeps the alarm sound as a mute flag, so 0 is the audible value
# and 1 is muted. Measured on a BF-30: with the display showing the alarm,
# 55 0f 00 made it sound and 55 0f 01 left it silent.
ALARM_AUDIBLE = 0x00
ALARM_MUTED = 0x01

# Whole degrees Celsius the base accepts as a target.
MIN_TARGET_C = 0
MAX_TARGET_C = 300


def encode_unit(celsius: bool = True) -> bytes:
    """Ask the base to show Celsius or Fahrenheit on its screen."""
    return bytes([COMMAND_PREFIX, COMMAND_UNIT, 1 if celsius else 0])


def encode_target(probe: int, target_c: float, *, celsius: bool = True) -> bytes:
    """Set one probe's cooking target, given in Celsius.

    ``probe`` is 1-based, in the same order the temperature channels come in.
    The base reads the number in whatever unit its screen shows, so a
    Fahrenheit screen is sent the converted value, rounded to the whole
    degree the base accepts. ``target_c`` is always the Celsius value Home
    Assistant shows, whatever the base's screen says.
    """
    if not MIN_CHANNELS <= probe <= MAX_CHANNELS:
        raise CommandError(f"probe must be {MIN_CHANNELS}..{MAX_CHANNELS}, got {probe}")
    if not MIN_TARGET_C <= round(target_c) <= MAX_TARGET_C:
        raise CommandError(f"target must be {MIN_TARGET_C}..{MAX_TARGET_C} C, got {target_c}")
    value = round(to_display_units(target_c, celsius))
    return bytes(
        [COMMAND_PREFIX, COMMAND_TARGET, probe, (value >> 8) & 0xFF, value & 0xFF]
    )


def to_display_units(celsius_value: float, celsius: bool = True) -> float:
    """Convert a Celsius number into the unit the base's screen shows.

    Measured on a BF-30: the temperature the base sends is always Celsius,
    but a target written to it is read in the screen's unit. So 49 while the
    screen says F is a 49 F target, which is 9.4 C.
    """
    return celsius_value if celsius else celsius_value * 9 / 5 + 32


def encode_alarm_sound(on: bool = True) -> bytes:
    """Make the base's alarm audible, or mute it.

    ``on`` is the plain meaning: True leaves the alarm audible. The byte
    the base wants is its mute flag, so the value is flipped here.
    """
    return bytes([COMMAND_PREFIX, COMMAND_ALARM, ALARM_AUDIBLE if on else ALARM_MUTED])


def encode_keepalive() -> bytes:
    """The base expects this every few minutes while a link is held open."""
    return bytes([COMMAND_PREFIX, COMMAND_KEEPALIVE, 0x00])
