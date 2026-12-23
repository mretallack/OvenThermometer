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


def play(monkeypatch, tmp_path, script, settings=None, store=None, sends=(), write_error=None):
    """Run the loop over a scripted set of reads; report what it did.

    ``script`` holds one entry per read: a temperature, None for a base that
    cannot be found, or an exception to raise instead of reading. The last
    entry repeats for every read after it. ``sends`` holds commands as Home
    Assistant would publish them, as (kind, payload) pairs, and ``write_error``
    is raised by the first write to the base.
    """
    publisher = FakePublisher()
    writes: list = []
    reads = {"n": 0}
    written = {"n": 0}

    async def fake_read_once(address, channels, **kwargs):
        index = reads["n"]
        reads["n"] = index + 1
        step = script[index] if index < len(script) else script[-1]
        if isinstance(step, BaseException):
            raise step
        if step is None:
            raise main.ThermometerUnavailable("no device advertising")
        return (step,) * channels

    async def fake_write_command(address, payloads, **kwargs):
        if write_error is not None and written["n"] == 0:
            written["n"] = 1
            raise write_error
        written["n"] += 1
        writes.append(payloads)

    monkeypatch.setattr(main, "read_once", fake_read_once)
    monkeypatch.setattr(main, "write_command", fake_write_command)

    if store is None:
        store = StateStore(tmp_path / "state.json")
    remembered = settings or {"target_c": 33, "alarm_sound": True, "celsius": True}

    async def scenario():
        task = asyncio.create_task(main.run_loop(CONFIG, publisher, store, remembered))
        try:
            await asyncio.sleep(0.05)
            for kind, payload in sends:
                publisher.callback(kind, payload)
            await asyncio.sleep(0.15)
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


# The Bluetooth plumbing breaking underneath the bridge, rather than the base
# being away. It arrives as a plain error no reader knows about, and used to
# end the whole run.


class FlakyStore(StateStore):
    """A store that fails its first write, then works."""

    def __init__(self, path):
        super().__init__(path)
        self.failures = 1

    def save(self, settings):
        if self.failures:
            self.failures -= 1
            raise OSError("the disk went away")
        super().save(settings)


def test_an_unknown_error_does_not_stop_the_loop(monkeypatch, tmp_path):
    # EOFError from dbus-fast, when the D-Bus socket closes mid-scan.
    publisher, _writes = play(
        monkeypatch, tmp_path, [EOFError("D-Bus socket closed"), None, 30.0]
    )

    # It is treated as a miss, and the loop carries on reading.
    assert publisher.calls.count("readings") > 5
    assert publisher.calls[-1] == "close"


def test_two_unknown_errors_in_a_row_say_the_base_is_offline(monkeypatch, tmp_path):
    publisher, _writes = play(
        monkeypatch, tmp_path, [EOFError("one"), EOFError("two"), 30.0, 30.0]
    )

    # No reading in hand is the same truth to Home Assistant either way.
    assert publisher.calls.count("offline") == 1
    assert publisher.calls.count("online") == 1


def test_a_start_up_write_that_goes_wrong_does_not_stop_the_loop(monkeypatch, tmp_path):
    # Where every one of the live crashes happened: the settings go on the
    # base before the first reading, and the scan underneath them can break.
    publisher, writes = play(
        monkeypatch, tmp_path, [30.0], write_error=EOFError("D-Bus socket closed")
    )

    assert publisher.calls.count("readings") > 5
    assert publisher.calls[-1] == "close"
    # The first good reading tries the settings again, and they went on.
    assert len(writes) == 1
    assert writes[0] == [
        encode_unit(True),
        encode_target(1, 33, celsius=True),
        b"\x55\x0f\x01",
        b"\x55\x0f\x00",
    ]


def test_a_command_that_goes_wrong_does_not_stop_later_commands(monkeypatch, tmp_path):
    publisher, writes = play(
        monkeypatch,
        tmp_path,
        [30.0],
        store=FlakyStore(tmp_path / "state.json"),
        sends=[("target", "40"), ("target", "45")],
    )

    # The start-up push, then one per command: the second command was still
    # handled after the first one blew up on the way to the state file.
    assert len(writes) == 3
    assert encode_target(1, 45, celsius=True) in writes[2]
    assert publisher.calls[-1] == "close"
