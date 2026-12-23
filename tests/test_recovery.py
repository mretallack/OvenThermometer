"""The loop when the base goes quiet and then answers again.

Home Assistant has to be told both ways: `offline` while the base is away,
and `online` once it is back, or every entity it owns stays unavailable
however well the readings are coming in. A base that has been switched off
and on has also forgotten its settings, so they go back on it.
"""

import asyncio

from bfour_thermometer import main
from bfour_thermometer.protocol import encode_target, encode_unit
from bfour_thermometer.state import StateStore

CONFIG = {
    "mqtt": {
        "broker": "localhost",
        "base_topic": "bfour",
        "discovery_prefix": "homeassistant",
    },
    "bluetooth": {"address": "AA:BB:CC:DD:EE:FF", "channels": 1},
    "device": {"id": "bfour_thermometer", "name": "Oven Thermometer"},
    "poll_seconds": 0.01,
    "resolve_timeout": 0.01,
    "packet_timeout": 0.01,
    "cooking": {
        "target_c": 33,
        "alarm_sound": True,
        "alarm_beeps": 1,
        "alarm_beep_gap": 0.2,
        "alarm_repeat_seconds": 0,
    },
    "display": {"celsius": True},
}


class FakePublisher:
    """Records, in order, what the loop tells Home Assistant."""

    def __init__(self) -> None:
        self.calls: list = []

    def publish_offline(self) -> None:
        self.calls.append("offline")

    def publish_online(self) -> None:
        self.calls.append("online")

    def publish_readings(self, temperatures, timestamp) -> None:
        self.calls.append("readings")

    def publish_target_reached(self, reached) -> None:
        self.calls.append("reached")

    def publish_settings(self, target_c, alarm_sound, celsius=True) -> None:
        self.calls.append("settings")

    def publish_unit(self, celsius) -> None:
        self.calls.append("unit")

    def publish_target(self, target_c) -> None:
        self.calls.append("target")

    def publish_alarm_sound(self, on) -> None:
        self.calls.append("alarm")

    def set_settings(self, target_c, alarm_sound, celsius=True) -> None:
        self.calls.append("set_settings")

    def subscribe_commands(self, callback) -> None:
        self.callback = callback

    def close(self) -> None:
        self.calls.append("close")


def play(monkeypatch, tmp_path, script, settings=None):
    """Run the loop over a scripted set of reads; report what it did.

    ``script`` holds one entry per read: a temperature, or None for a base
    that cannot be found. The last entry repeats for every read after it.
    """
    publisher = FakePublisher()
    writes: list = []
    reads = {"n": 0}

    async def fake_read_once(address, channels, **kwargs):
        index = reads["n"]
        reads["n"] = index + 1
        step = script[index] if index < len(script) else script[-1]
        if step is None:
            raise main.ThermometerUnavailable("no device advertising")
        return (step,) * channels

    async def fake_write_command(address, payloads, **kwargs):
        writes.append(payloads)

    monkeypatch.setattr(main, "read_once", fake_read_once)
    monkeypatch.setattr(main, "write_command", fake_write_command)

    store = StateStore(tmp_path / "state.json")
    remembered = settings or {"target_c": 33, "alarm_sound": True, "celsius": True}

    async def scenario():
        task = asyncio.create_task(main.run_loop(CONFIG, publisher, store, remembered))
        try:
            await asyncio.sleep(0.2)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())
    return publisher, writes


def test_a_base_that_comes_back_is_announced_once(monkeypatch, tmp_path):
    # Awake, then gone for long enough to be declared offline, then back.
    publisher, writes = play(monkeypatch, tmp_path, [30.0, None, None, None, 30.0])

    assert publisher.calls.count("offline") == 1
    assert publisher.calls.count("online") == 1
    assert publisher.calls.index("offline") < publisher.calls.index("online")
    # Online is not announced again on every later good read, and the loop
    # keeps reading afterwards rather than stopping at the announcement.
    assert publisher.calls[-1] == "close"
    assert publisher.calls.count("readings") > 5


def test_a_base_that_comes_back_is_told_its_settings_again(monkeypatch, tmp_path):
    _publisher, writes = play(monkeypatch, tmp_path, [30.0, None, None, None, 30.0])

    # The start-up push, then one lighter push when the base answered again.
    assert len(writes) == 2
    assert writes[0] == [
        encode_unit(True),
        encode_target(1, 33, celsius=True),
        b"\x55\x0f\x01",
        b"\x55\x0f\x00",
    ]
    # The unit and the target, and no arming: a base that has just come back
    # may be sitting at the target, and arming it would beep.
    assert writes[1] == [encode_unit(True), encode_target(1, 33, celsius=True)]


def test_a_muted_alarm_is_muted_again_on_a_base_that_comes_back(monkeypatch, tmp_path):
    _publisher, writes = play(
        monkeypatch,
        tmp_path,
        [30.0, None, None, None, 30.0],
        settings={"target_c": 33, "alarm_sound": False, "celsius": True},
    )

    assert writes[1][-1] == b"\x55\x0f\x01"


def test_one_missed_read_is_not_an_offline(monkeypatch, tmp_path):
    publisher, writes = play(monkeypatch, tmp_path, [30.0, None, 30.0])

    # One hiccup is not worth telling Home Assistant about.
    assert "offline" not in publisher.calls
    assert "online" not in publisher.calls
    # And nothing is re-sent to a base that never went away.
    assert len(writes) == 1
