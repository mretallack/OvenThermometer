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
    ThermometerNotFound,
    ThermometerUnavailable,
    discover,
    read_once,
    write_command,
)
from .protocol import CommandError, encode_alarm_sound, encode_target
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


def state_path_for(config_path: str | Path) -> Path:
    """Where to keep the settings Home Assistant changed, next to config.yaml."""
    return Path(config_path).resolve().parent / "state.json"


def load_settings(config: dict, store: StateStore) -> dict:
    """The target and alarm setting, from state.json where it exists."""
    return store.load(
        {
            "target_c": int(round(float(config["cooking"]["target_c"]))),
            "alarm_sound": bool(config["cooking"]["alarm_sound"]),
        }
    )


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
    print("Target reached: " + ("yes" if target_reached(temperatures, settings["target_c"]) else "no"))
    return 0


async def cmd_set_target(config: dict, target_c: float, store: StateStore, settings: dict) -> int:
    address = config["bluetooth"]["address"]
    if not address:
        print("bluetooth.address is empty in config.yaml. Run with --discover first.")
        return 2
    channels = int(config["bluetooth"]["channels"])
    try:
        frames = [encode_target(probe, target_c) for probe in range(1, channels + 1)]
    except CommandError as exc:
        print(f"Target not sent: {exc}")
        return 2
    try:
        for frame in frames:
            await write_command(
                address, frame, resolve_timeout=float(config["resolve_timeout"])
            )
    except (ThermometerNotFound, ThermometerUnavailable) as exc:
        print(f"Target not sent: {exc}")
        return 1
    settings["target_c"] = round(target_c)
    store.save(settings)
    print(f"Sent target {settings['target_c']} \u00b0C to the base at {address}.")
    return 0


async def run_loop(config: dict, publisher: Publisher, store: StateStore, settings: dict) -> None:
    address = config["bluetooth"]["address"]
    channels = int(config["bluetooth"]["channels"])
    poll_seconds = float(config["poll_seconds"])
    resolve_timeout = float(config["resolve_timeout"])
    packet_timeout = float(config["packet_timeout"])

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

    publisher.subscribe_commands(
        lambda kind, payload: loop.call_soon_threadsafe(commands.put_nowait, (kind, payload))
    )
    publisher.set_settings(settings["target_c"], settings["alarm_sound"])

    async def write_to_base(payload: bytes) -> bool:
        """Send one command on the shared link; False when the base is away."""
        async with ble_lock:
            try:
                await write_command(address, payload, resolve_timeout=resolve_timeout)
            except (ThermometerNotFound, ThermometerUnavailable) as exc:
                LOGGER.warning("could not send %s: %s", payload.hex(" "), exc)
                return False
        return True

    async def handle_commands() -> None:
        nonlocal reached
        while True:
            kind, payload = await commands.get()
            if kind == "target":
                try:
                    target_c = float(payload)
                    frames = [
                        encode_target(probe, target_c) for probe in range(1, channels + 1)
                    ]
                except (ValueError, CommandError) as exc:
                    LOGGER.warning("ignoring target command %r: %s", payload, exc)
                    publisher.publish_target(settings["target_c"])
                    continue
                sent = True
                for frame in frames:
                    if not await write_to_base(frame):
                        sent = False
                        break
                if sent:
                    settings["target_c"] = round(target_c)
                    store.save(settings)
                    LOGGER.info("target on the base is now %d \u00b0C", settings["target_c"])
                    # The base sounds its alarm from the reading it already
                    # has, so the reached state can change right now.
                    reached = target_reached(latest, settings["target_c"])
                    publisher.publish_target_reached(reached)
                # Either way, report what the base is actually set to, so the
                # number in Home Assistant never drifts from reality.
                publisher.publish_target(settings["target_c"])
            elif kind == "alarm":
                on = payload.strip().upper() in ON_VALUES
                if await write_to_base(encode_alarm_sound(on)):
                    settings["alarm_sound"] = on
                    store.save(settings)
                    LOGGER.info("alarm sound on the base is now %s", "on" if on else "off")
                publisher.publish_alarm_sound(settings["alarm_sound"])

    worker = asyncio.create_task(handle_commands())
    LOGGER.info(
        "reading %s (%d channel(s)) every %gs, target %d \u00b0C",
        address,
        channels,
        poll_seconds,
        settings["target_c"],
    )

    failures = 0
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
            except (ThermometerNotFound, ThermometerUnavailable) as exc:
                failures += 1
                LOGGER.warning("read failed (%d in a row): %s", failures, exc)
                if failures == OFFLINE_AFTER_FAILURES:
                    publisher.publish_offline()
            else:
                if failures:
                    LOGGER.info("reading again after %d failure(s)", failures)
                failures = 0
                latest = temperatures
                timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                shown = ", ".join(
                    "none" if value is None else f"{value:.1f}" for value in temperatures
                )
                reached = target_reached(temperatures, settings["target_c"])
                LOGGER.info(
                    "%s \u00b0C (target %d \u00b0C: %s) at %s",
                    shown,
                    settings["target_c"],
                    "reached" if reached else "still cooking",
                    timestamp,
                )
                publisher.publish_readings(temperatures, timestamp)
                publisher.publish_target_reached(reached)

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
