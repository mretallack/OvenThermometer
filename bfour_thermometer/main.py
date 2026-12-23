"""Read the BFOUR base over Bluetooth and publish the results to MQTT.

Run it:

    python -m bfour_thermometer.main                    # the normal loop
    python -m bfour_thermometer.main --discover          # find the base's address
    python -m bfour_thermometer.main --once              # one reading, printed
    python -m bfour_thermometer.main --set-target 49     # set the target, printed

The loop also listens for the target and alarm commands Home Assistant
publishes, and writes them to the base over Bluetooth. The base never
reports them back, so the last value written is remembered in state.json.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config as config_module
from .ble_reader import (
    WRITE_GAP,
    ThermometerNotFound,
    ThermometerUnavailable,
    discover,
    read_once,
    write_command,
)
from .protocol import (
    CommandError,
    encode_alarm_sound,
    encode_target,
    encode_unit,
    to_display_units,
)
from .publisher import Publisher
from .state import StateStore

LOGGER = logging.getLogger("bfour_thermometer")

# Publish "offline" only after this many misses in a row, so one hiccup does
# not flicker the sensors in Home Assistant.
OFFLINE_AFTER_FAILURES = 2

# Payloads Home Assistant sends on the alarm switch that mean "on".
ON_VALUES = {"ON", "1", "TRUE", "YES"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BFOUR thermometer to MQTT bridge")
    parser.add_argument("-c", "--config", default="config.yaml", help="path to config.yaml")
    parser.add_argument("--discover", action="store_true", help="scan for nearby Bluetooth LE devices and exit")
    parser.add_argument("--once", action="store_true", help="take one reading, print it, and exit")
    parser.add_argument(
        "--set-target",
        type=float,
        metavar="C",
        help="write a cooking target in whole degrees Celsius to the base and exit",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log every step")
    return parser


def target_reached(temperatures: tuple[float | None, ...], target_c: float) -> bool:
    """True when any probe that is fitted has reached the cooking target.

    A target of 0 (or less) means "no target set", so nothing is reached.
    """
    if target_c is None or target_c <= 0:
        return False
    return any(value is not None and value >= target_c for value in temperatures)


def alarm_frames(audible: bool) -> list[bytes]:
    """The alarm sound, in the order the base has to hear it.

    The base only starts sounding when the flag *changes* to audible: writing
    the audible value again while it already holds it does nothing. So an
    audible alarm is written as muted and then audible, in one link, which is
    the sequence measured to make a BF-30 sound while its display shows the
    alarm.
    """
    if not audible:
        return [encode_alarm_sound(False)]
    return [encode_alarm_sound(False), encode_alarm_sound(True)]


def beep_frames(beeps: int) -> list[bytes]:
    """Frames for a run of beeps, one per change to audible.

    The base beeps once for each change, so this is what an alarm actually
    sounds like: muted, audible, muted, audible, and so on. Turned into
    seconds by ``alarm_beep_gap`` on the way out.
    """
    frames: list[bytes] = []
    for _ in range(max(1, beeps)):
        frames += alarm_frames(True)
    return frames


def settings_frames(settings: dict, channels: int) -> list[bytes]:
    """The base's settings, in the order it has to hear them.

    The screen unit comes first, because that is the unit the base reads the
    target in. The alarm sound comes last.
    """
    frames = [encode_unit(settings["celsius"])]
    for probe in range(1, channels + 1):
        frames.append(
            encode_target(probe, settings["target_c"], celsius=settings["celsius"])
        )
    frames += alarm_frames(settings["alarm_sound"])
    return frames


def recovery_frames(settings: dict, channels: int) -> list[bytes]:
    """What to put back on a base that has just come back.

    A base that was switched off and on again has forgotten what it was told,
    so its screen unit and its target go back on it. The alarm's mute flag is
    re-sent only when it should be muted: the frame that changes it to
    audible makes the base beep once, and a base returning from the mains must
    not sound like a finished roast. While the alarm is armed the base's own
    alarm is left as it is, because this bridge rings the base itself when a
    probe reaches the target.
    """
    frames = [encode_unit(settings["celsius"])]
    for probe in range(1, channels + 1):
        frames.append(
            encode_target(probe, settings["target_c"], celsius=settings["celsius"])
        )
    if not settings["alarm_sound"]:
        frames.append(encode_alarm_sound(False))
    return frames


def state_path_for(config_path: str | Path) -> Path:
    """Where to keep the settings Home Assistant changed, next to config.yaml."""
    return Path(config_path).resolve().parent / "state.json"


def load_settings(config: dict, store: StateStore) -> dict:
    """The target, alarm and unit setting, from state.json where it exists."""
    return store.load(
        {
            "target_c": int(round(float(config["cooking"]["target_c"]))),
            "alarm_sound": bool(config["cooking"]["alarm_sound"]),
            "celsius": bool(config["display"]["celsius"]),
        }
    )


def parse_unit(payload: str) -> bool | None:
    """True for Celsius and False for Fahrenheit; None if it makes no sense."""
    value = payload.strip().lower()
    if value in {"c", "celsius", "\u00b0c"}:
        return True
    if value in {"f", "fahrenheit", "\u00b0f"}:
        return False
    return None


async def cmd_discover(timeout: float) -> int:
    print(f"Scanning for {timeout:g}s ...")
    devices = await discover(timeout)
    if not devices:
        print("No Bluetooth LE devices found.")
        return 1
    print(f"\n{'Address':<20} {'RSSI':>6}  Name")
    for device in devices:
        name = device["name"] or "(no name)"
        print(f"{device['address']:<20} {device['rssi']:>6}  {name}")
    print(
        "\nYour base advertises as \"Grill BT5.0\". Copy its address into "
        "bluetooth.address in config.yaml."
    )
    return 0


async def cmd_once(config: dict, settings: dict) -> int:
    address = config["bluetooth"]["address"]
    if not address:
        print("bluetooth.address is empty in config.yaml. Run with --discover first.")
        return 2
    try:
        temperatures = await read_once(
            address,
            int(config["bluetooth"]["channels"]),
            resolve_timeout=float(config["resolve_timeout"]),
            packet_timeout=float(config["packet_timeout"]),
        )
    except (ThermometerNotFound, ThermometerUnavailable) as exc:
        print(f"Read failed: {exc}")
        return 1
    for index, value in enumerate(temperatures):
        shown = "--.-" if value is None else f"{value:.1f}"
        print(f"Channel {index + 1}: {shown} \u00b0C")
    print(f"Target: {settings['target_c']} \u00b0C")
    print("Screen unit: \u00b0" + ("C" if settings["celsius"] else "F"))
    print("Target reached: " + ("yes" if target_reached(temperatures, settings["target_c"]) else "no"))
    return 0


async def cmd_set_target(config: dict, target_c: float, store: StateStore, settings: dict) -> int:
    address = config["bluetooth"]["address"]
    if not address:
        print("bluetooth.address is empty in config.yaml. Run with --discover first.")
        return 2
    channels = int(config["bluetooth"]["channels"])
    try:
        frames = [encode_unit(settings["celsius"])] + [
            encode_target(probe, target_c, celsius=settings["celsius"])
            for probe in range(1, channels + 1)
        ]
    except CommandError as exc:
        print(f"Target not sent: {exc}")
        return 2
    try:
        await write_command(
            address, frames, resolve_timeout=float(config["resolve_timeout"])
        )
    except (ThermometerNotFound, ThermometerUnavailable) as exc:
        print(f"Target not sent: {exc}")
        return 1
    settings["target_c"] = round(target_c)
    store.save(settings)
    unit = "C" if settings["celsius"] else "F"
    shown = to_display_units(target_c, settings["celsius"])
    print(f"Sent target {settings['target_c']} \u00b0C to the base at {address}.")
    print(f"Its screen is set to \u00b0{unit}, so it will show {round(shown)} \u00b0{unit}.")
    return 0


async def run_loop(config: dict, publisher: Publisher, store: StateStore, settings: dict) -> None:
    address = config["bluetooth"]["address"]
    channels = int(config["bluetooth"]["channels"])
    poll_seconds = float(config["poll_seconds"])
    resolve_timeout = float(config["resolve_timeout"])
    packet_timeout = float(config["packet_timeout"])
    cooking = config["cooking"]
    alarm_beeps = int(cooking.get("alarm_beeps", 6))
    alarm_beep_gap = float(cooking.get("alarm_beep_gap", 1.0))
    alarm_repeat_seconds = float(cooking.get("alarm_repeat_seconds", 60))

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - not on this platform
            pass

    # Commands from Home Assistant arrive on paho's network thread, so they
    # are handed to this event loop through a queue. Reads and writes share
    # one Bluetooth link, so they take it in turns.
    commands: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    ble_lock = asyncio.Lock()
    latest: tuple[float | None, ...] = tuple([None] * channels)
    reached = False
    # Whether the last reading was already at the target, so the base is told
    # to sound once per crossing rather than on every poll.
    was_reached = False
    # When the base was last rung, so the alarm can repeat while the probe
    # stays at the target.
    last_ring = 0.0

    publisher.subscribe_commands(
        lambda kind, payload: loop.call_soon_threadsafe(commands.put_nowait, (kind, payload))
    )
    publisher.set_settings(
        settings["target_c"], settings["alarm_sound"], settings["celsius"]
    )

    async def write_to_base(payloads: bytes | list[bytes], gap: float | None = None) -> bool:
        """Send commands on the shared link; False when the base is away."""
        async with ble_lock:
            try:
                await write_command(
                    address,
                    payloads,
                    resolve_timeout=resolve_timeout,
                    gap=gap if gap else WRITE_GAP,
                )
            except (ThermometerNotFound, ThermometerUnavailable) as exc:
                shown = payloads.hex(" ") if isinstance(payloads, bytes) else ", ".join(
                    item.hex(" ") for item in payloads
                )
                LOGGER.warning("could not send %s: %s", shown, exc)
                return False
        return True

    async def push_settings() -> bool:
        """Write the unit, the target and the alarm, over one Bluetooth link."""
        return await write_to_base(settings_frames(settings, channels))

    async def resume_settings() -> bool:
        """Put the settings back on a base that has just come back.

        Lighter than a full push: see recovery_frames for why the alarm is
        not armed here.
        """
        if not await write_to_base(recovery_frames(settings, channels)):
            return False
        LOGGER.info("base is back: screen unit and target re-sent")
        return True

    async def ring_the_base() -> bool:
        """Beep the base, a run of beeps rather than one.

        The base beeps once per change to audible, so a single command is a
        single short beep. An alarm is a run of them.
        """
        # Two frames per beep, so half the requested gap between frames.
        gap = max(0.2, alarm_beep_gap / 2)
        if not await write_to_base(beep_frames(alarm_beeps), gap=gap):
            return False
        LOGGER.info("beeped the base %d time(s)", alarm_beeps)
        return True

    def publish_settings() -> None:
        publisher.publish_settings(
            settings["target_c"], settings["alarm_sound"], settings["celsius"]
        )

    async def handle_command(kind: str, payload: str) -> None:
        nonlocal reached, settings_pushed, was_reached, last_ring
        if kind == "target":
            try:
                target_c = float(payload)
                # Check before touching the base, so a silly value leaves
                # both ends exactly as they were.
                for probe in range(1, channels + 1):
                    encode_target(probe, target_c, celsius=settings["celsius"])
            except (ValueError, CommandError) as exc:
                LOGGER.warning("ignoring target command %r: %s", payload, exc)
                publish_settings()
                return
            settings["target_c"] = round(target_c)
        elif kind == "alarm":
            settings["alarm_sound"] = payload.strip().upper() in ON_VALUES
        elif kind == "unit":
            celsius = parse_unit(payload)
            if celsius is None:
                LOGGER.warning("ignoring unit command %r", payload)
                publisher.publish_unit(settings["celsius"])
                return
            settings["celsius"] = celsius
        else:  # pragma: no cover - the topic map only knows the three above
            return

        if await push_settings():
            settings_pushed = True
            store.save(settings)
            unit = "C" if settings["celsius"] else "F"
            LOGGER.info(
                "base settings: target %d \u00b0C (shown as %d \u00b0%s), alarm %s, screen \u00b0%s",
                settings["target_c"],
                round(to_display_units(settings["target_c"], settings["celsius"])),
                unit,
                "audible" if settings["alarm_sound"] else "muted",
                unit,
            )
            # The base alarms from the reading it already has, so the
            # reached state can change right now, and if the target moved
            # below the probe that is a crossing like any other.
            reached_before = reached
            reached = target_reached(latest, settings["target_c"])
            if reached and not reached_before and settings["alarm_sound"]:
                if await ring_the_base():
                    last_ring = loop.time()
            was_reached = reached
            publisher.publish_target_reached(reached)
        # Whether the write worked or not, report what the base now holds,
        # so nothing in Home Assistant drifts from what the base has.
        publish_settings()

    async def handle_commands() -> None:
        while True:
            kind, payload = await commands.get()
            try:
                await handle_command(kind, payload)
            except Exception:
                # This loop is the only thing that ever reads that queue, so
                # nothing it meets may end it: a task that dies here takes
                # every later command from Home Assistant with it, silently.
                LOGGER.exception("unexpected error while handling a %s command", kind)

    worker = asyncio.create_task(handle_commands())
    LOGGER.info(
        "reading %s (%d channel(s)) every %gs, target %d \u00b0C",
        address,
        channels,
        poll_seconds,
        settings["target_c"],
    )

    # Put the remembered settings on the base at start-up, so its screen and
    # its target match what Home Assistant shows. If the base is away, the
    # first good reading tries again.
    try:
        settings_pushed = await push_settings()
    except Exception:
        # The scans that write the settings are the first thing this run does,
        # and the most likely place for the Bluetooth plumbing to be broken.
        # The loop below retries as soon as it has a reading.
        LOGGER.exception("could not put the start-up settings on the base")
        settings_pushed = False
    if settings_pushed:
        LOGGER.info("settings written to the base")

    failures = 0
    offline_announced = False
    try:
        while not stop.is_set():
            try:
                async with ble_lock:
                    temperatures = await read_once(
                        address,
                        channels,
                        resolve_timeout=resolve_timeout,
                        packet_timeout=packet_timeout,
                    )
            except Exception as exc:
                failures += 1
                if isinstance(exc, (ThermometerNotFound, ThermometerUnavailable)):
                    LOGGER.warning("read failed (%d in a row): %s", failures, exc)
                else:
                    # A fault the reader does not know about. The bridge is a
                    # service, so one bad poll must not end the run: it is
                    # counted as a miss, the whole traceback is logged, and the
                    # next poll tries again.
                    LOGGER.exception("unexpected error while reading (%d in a row)", failures)
                if failures == OFFLINE_AFTER_FAILURES:
                    publisher.publish_offline()
                    offline_announced = True
            else:
                if failures:
                    LOGGER.info("reading again after %d failure(s)", failures)
                if offline_announced:
                    # Home Assistant was told the bridge had lost the base, and
                    # nothing else ever tells it otherwise: without this, every
                    # entity stays unavailable until the bridge next reconnects,
                    # however well the reads are going.
                    publisher.publish_online()
                    offline_announced = False
                    if settings_pushed:
                        # It may have been switched off and on while it was
                        # quiet, and a base that has just come back has
                        # forgotten what it was told.
                        await resume_settings()
                failures = 0
                latest = temperatures
                timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                shown = ", ".join(
                    "none" if value is None else f"{value:.1f}" for value in temperatures
                )
                # Read the target once: a command from Home Assistant can
                # land while the base is being told to sound, and the log
                # should say what was actually judged against, not what the
                # target became in the meantime.
                target_now = settings["target_c"]
                reached = target_reached(temperatures, target_now)
                now = loop.time()
                if reached and settings["alarm_sound"]:
                    if not was_reached:
                        # A probe has just reached the target: this is the alarm.
                        if await ring_the_base():
                            last_ring = now
                    elif alarm_repeat_seconds > 0 and now - last_ring >= alarm_repeat_seconds:
                        # Still at the target and nothing has stopped it, so
                        # say so again: the base's own alarm does not latch,
                        # and its front button is not visible from here.
                        if await ring_the_base():
                            last_ring = now
                was_reached = reached
                LOGGER.info(
                    "%s \u00b0C (target %d \u00b0C: %s) at %s",
                    shown,
                    target_now,
                    "reached" if reached else "still cooking",
                    timestamp,
                )
                publisher.publish_readings(temperatures, timestamp)
                publisher.publish_target_reached(reached)
                if not settings_pushed:
                    # The base was away when the loop started: try again now
                    # that it is clearly awake.
                    settings_pushed = await push_settings()

            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        LOGGER.info("stopping")
        publisher.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    if args.discover:
        return asyncio.run(cmd_discover(30.0))

    try:
        config = config_module.load_config(args.config)
    except config_module.ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 2

    if args.set_target is not None:
        store = StateStore(state_path_for(args.config))
        return asyncio.run(
            cmd_set_target(config, args.set_target, store, load_settings(config, store))
        )

    if args.once:
        store = StateStore(state_path_for(args.config))
        return asyncio.run(cmd_once(config, load_settings(config, store)))

    if not config_module.has_address(config):
        print(
            "bluetooth.address is empty in config.yaml. Run "
            "`python -m bfour_thermometer.main --discover` to find the base's address."
        )
        return 2

    store = StateStore(state_path_for(args.config))
    settings = load_settings(config, store)
    publisher = Publisher(config)
    publisher.connect()
    try:
        asyncio.run(run_loop(config, publisher, store, settings))
    finally:
        publisher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
