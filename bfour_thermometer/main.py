"""Read the BFOUR base over Bluetooth and publish the results to MQTT.

Run it:

    python -m bfour_thermometer.main                # the normal loop
    python -m bfour_thermometer.main --discover      # find the base's address
    python -m bfour_thermometer.main --once          # one reading, printed
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from datetime import datetime, timezone

from . import config as config_module
from .ble_reader import ThermometerNotFound, ThermometerUnavailable, discover, read_once
from .publisher import Publisher

LOGGER = logging.getLogger("bfour_thermometer")

# Publish "offline" only after this many misses in a row, so one hiccup does
# not flicker the sensors in Home Assistant.
OFFLINE_AFTER_FAILURES = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BFOUR thermometer to MQTT bridge")
    parser.add_argument("-c", "--config", default="config.yaml", help="path to config.yaml")
    parser.add_argument("--discover", action="store_true", help="scan for nearby Bluetooth LE devices and exit")
    parser.add_argument("--once", action="store_true", help="take one reading, print it, and exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every step")
    return parser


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


async def cmd_once(config: dict) -> int:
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
    return 0


async def run_loop(config: dict, publisher: Publisher) -> None:
    address = config["bluetooth"]["address"]
    channels = int(config["bluetooth"]["channels"])
    poll_seconds = float(config["poll_seconds"])
    failures = 0
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - not on this platform
            pass

    LOGGER.info("reading %s (%d channel(s)) every %gs", address, channels, poll_seconds)
    while not stop.is_set():
        try:
            temperatures = await read_once(
                address,
                channels,
                resolve_timeout=float(config["resolve_timeout"]),
                packet_timeout=float(config["packet_timeout"]),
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
            timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            shown = ", ".join(
                "none" if value is None else f"{value:.1f}" for value in temperatures
            )
            LOGGER.info("%s \u00b0C (%s)", shown, timestamp)
            publisher.publish_readings(temperatures, timestamp)

        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
        except asyncio.TimeoutError:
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

    if args.once:
        return asyncio.run(cmd_once(config))

    if not config_module.has_address(config):
        print(
            "bluetooth.address is empty in config.yaml. Run "
            "`python -m bfour_thermometer.main --discover` to find the base's address."
        )
        return 2

    publisher = Publisher(config)
    publisher.connect()
    try:
        asyncio.run(run_loop(config, publisher))
    finally:
        publisher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
