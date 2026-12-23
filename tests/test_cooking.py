"""Tests for deciding when the base's target counts as reached."""

from bfour_thermometer.main import target_reached


def test_a_probe_at_the_target_is_reached():
    assert target_reached((49.0,), 49) is True


def test_a_probe_past_the_target_is_reached():
    assert target_reached((52.5,), 49) is True


def test_a_probe_below_the_target_is_not_reached():
    assert target_reached((48.9,), 49) is False


def test_any_probe_reaching_counts():
    assert target_reached((20.0, None, 60.0), 49) is True


def test_no_probe_fitted_is_never_reached():
    assert target_reached((None, None), 49) is False


def test_a_target_of_zero_means_no_target():
    assert target_reached((80.0,), 0) is False
    assert target_reached((80.0,), None) is False


def test_the_unit_command_is_understood_in_words_or_letters():
    from bfour_thermometer.main import parse_unit

    assert parse_unit("C") is True
    assert parse_unit("celsius") is True
    assert parse_unit("\u00b0C") is True
    assert parse_unit("F") is False
    assert parse_unit(" fahrenheit ") is False
    assert parse_unit("\u00b0F") is False
    assert parse_unit("kelvin") is None


def test_the_alarm_is_written_as_a_change_not_a_value():
    from bfour_thermometer.main import alarm_frames

    # The base only starts sounding when the flag changes, so audible is
    # muted first, then audible, in one link.
    assert alarm_frames(True) == [b"\x55\x0f\x01", b"\x55\x0f\x00"]
    # Muted is a single frame: there is nothing to change to.
    assert alarm_frames(False) == [b"\x55\x0f\x01"]


def test_every_setting_is_written_in_one_go_in_the_right_order():
    from bfour_thermometer.main import settings_frames

    frames = settings_frames({"target_c": 33, "alarm_sound": True, "celsius": True}, 1)
    # Unit first, because it decides how the target is read, then the target,
    # then the alarm sound.
    assert frames == [
        b"\x55\x01\x01",
        b"\x55\x02\x01\x00\x21",
        b"\x55\x0f\x01",
        b"\x55\x0f\x00",
    ]
    # A Fahrenheit screen gets the converted target.
    fahrenheit = settings_frames({"target_c": 33, "alarm_sound": False, "celsius": False}, 1)
    assert fahrenheit == [b"\x55\x01\x00", b"\x55\x02\x01\x00\x5b", b"\x55\x0f\x01"]


def test_a_run_of_beeps_is_a_run_of_changes():
    from bfour_thermometer.main import beep_frames

    # The base beeps once per change to audible, so three beeps is six frames.
    assert beep_frames(3) == [
        b"\x55\x0f\x01",
        b"\x55\x0f\x00",
        b"\x55\x0f\x01",
        b"\x55\x0f\x00",
        b"\x55\x0f\x01",
        b"\x55\x0f\x00",
    ]
    # A silly count still leaves one beep rather than none.
    assert beep_frames(0) == [b"\x55\x0f\x01", b"\x55\x0f\x00"]


def test_a_base_that_comes_back_is_reminded_of_its_unit_and_target():
    from bfour_thermometer.main import recovery_frames

    frames = recovery_frames({"target_c": 33, "alarm_sound": True, "celsius": True}, 1)
    # Unit first, then the target: both are inert, so they cannot make a sound.
    assert frames == [b"\x55\x01\x01", b"\x55\x02\x01\x00\x21"]


def test_a_base_that_comes_back_is_not_armed_out_loud():
    from bfour_thermometer.main import recovery_frames

    # Arming makes the base beep once, and a base that has just come back may
    # be sitting at the target. Only the mute direction is sent on recovery.
    frames = recovery_frames({"target_c": 33, "alarm_sound": True, "celsius": True}, 3)
    assert b"\x55\x0f\x00" not in frames
    assert b"\x55\x0f\x01" not in frames


def test_a_muted_alarm_is_still_muted_on_a_base_that_comes_back():
    from bfour_thermometer.main import recovery_frames

    frames = recovery_frames({"target_c": 33, "alarm_sound": False, "celsius": False}, 1)
    # Muting is silent, and a base that came back with its alarm audible has
    # to be silenced, because Home Assistant says the alarm is off.
    assert frames == [b"\x55\x01\x00", b"\x55\x02\x01\x00\x5b", b"\x55\x0f\x01"]
