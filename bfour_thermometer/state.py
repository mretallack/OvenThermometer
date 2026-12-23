"""Remember the settings Home Assistant changed, across restarts.

The base never reports its own target back, so the bridge keeps the target
and the alarm setting here instead. config.yaml seeds these the first time;
after that this file wins.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

LOGGER = logging.getLogger(__name__)


class StateStore:
    """A tiny JSON file holding the values Home Assistant can change."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self, defaults: dict) -> dict:
        """Return the defaults, with anything saved earlier on top."""
        state = dict(defaults)
        try:
            raw = json.loads(self.path.read_text())
        except FileNotFoundError:
            return state
        except (OSError, ValueError) as exc:
            LOGGER.warning("could not read %s: %s", self.path, exc)
            return state
        if not isinstance(raw, dict):
            LOGGER.warning("%s does not hold an object; using the defaults", self.path)
            return state
        for key, value in raw.items():
            if key in state:
                state[key] = value
        return state

    def save(self, state: dict) -> None:
        try:
            self.path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            LOGGER.warning("could not write %s: %s", self.path, exc)
