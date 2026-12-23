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
