"""Tests for the remembered settings, which the base never reports back."""

import json

from bfour_thermometer.state import StateStore

DEFAULTS = {"target_c": 49, "alarm_sound": True}


def test_defaults_are_used_when_nothing_is_saved(tmp_path):
    store = StateStore(tmp_path / "state.json")
    assert store.load(DEFAULTS) == DEFAULTS


def test_saved_values_win(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"target_c": 60, "alarm_sound": False}))
    assert StateStore(path).load(DEFAULTS) == {"target_c": 60, "alarm_sound": False}


def test_unknown_keys_are_ignored(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"target_c": 60, "left_over": 1}))
    assert StateStore(path).load(DEFAULTS) == {"target_c": 60, "alarm_sound": True}


def test_a_damaged_file_falls_back_to_the_defaults(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    assert StateStore(path).load(DEFAULTS) == DEFAULTS


def test_a_file_holding_a_list_falls_back_to_the_defaults(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("[1, 2, 3]")
    assert StateStore(path).load(DEFAULTS) == DEFAULTS


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "state.json"
    store = StateStore(path)
    store.save({"target_c": 74, "alarm_sound": False})
    assert store.load(DEFAULTS) == {"target_c": 74, "alarm_sound": False}
    # The file is plain JSON, so it can be read and edited by hand.
    assert json.loads(path.read_text())["target_c"] == 74


def test_save_into_a_missing_directory_does_not_raise(tmp_path):
    # Saving where the directory does not exist must warn, not raise.
    store = StateStore(tmp_path / "missing" / "state.json")
    store.save(DEFAULTS)
