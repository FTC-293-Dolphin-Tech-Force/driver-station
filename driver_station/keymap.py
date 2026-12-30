"""Which keyboard key stands for which gamepad input, separately for each driver."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Collection
from pathlib import Path

from robocol import Gamepad

log = logging.getLogger(__name__)

# Every input a key can stand for, grouped and labelled as on the Keyboard page.
INPUTS = {
    "Left stick": {
        "left_stick_up": "Up",
        "left_stick_down": "Down",
        "left_stick_left": "Left",
        "left_stick_right": "Right",
        "left_stick_button": "Press",
    },
    "Right stick": {
        "right_stick_up": "Up",
        "right_stick_down": "Down",
        "right_stick_left": "Left",
        "right_stick_right": "Right",
        "right_stick_button": "Press",
    },
    "D-pad": {"dpad_up": "Up", "dpad_down": "Down", "dpad_left": "Left", "dpad_right": "Right"},
    "Buttons": {"a": "A / Cross", "b": "B / Circle", "x": "X / Square", "y": "Y / Triangle"},
    "Bumpers and triggers": {
        "left_bumper": "Left bumper",
        "right_bumper": "Right bumper",
        "left_trigger": "Left trigger",
        "right_trigger": "Right trigger",
    },
    "Center": {"back": "Back / Share", "start": "Start / Options", "guide": "Guide / PS"},
}
INPUT_NAMES = [name for group in INPUTS.values() for name in group]
# The two inputs that move each axis: towards -1, then towards 1.
STICK_AXES = {
    "left_stick_x": ("left_stick_left", "left_stick_right"),
    "left_stick_y": ("left_stick_up", "left_stick_down"),
    "right_stick_x": ("right_stick_left", "right_stick_right"),
    "right_stick_y": ("right_stick_up", "right_stick_down"),
}
TRIGGERS = ("left_trigger", "right_trigger")
BUTTONS = [name for name in INPUT_NAMES if name not in TRIGGERS and not any(name in pair for pair in STICK_AXES.values())]

# Keys are KeyboardEvent.code values, which name a place on the keyboard whatever its language.
DEFAULT_KEYS = {
    "left_stick_up": "KeyW",
    "left_stick_down": "KeyS",
    "left_stick_left": "KeyA",
    "left_stick_right": "KeyD",
    "left_stick_button": "ShiftLeft",
    "right_stick_up": "ArrowUp",
    "right_stick_down": "ArrowDown",
    "right_stick_left": "ArrowLeft",
    "right_stick_right": "ArrowRight",
    "right_stick_button": "ShiftRight",
    "dpad_up": "KeyI",
    "dpad_down": "KeyK",
    "dpad_left": "KeyJ",
    "dpad_right": "KeyL",
    "a": "Space",
    "b": "KeyB",
    "x": "KeyX",
    "y": "KeyY",
    "left_bumper": "KeyQ",
    "right_bumper": "KeyE",
    "left_trigger": "KeyZ",
    "right_trigger": "KeyC",
    "back": "Backspace",
    "start": "Enter",
}
_KEY = re.compile(r"[A-Z][A-Za-z0-9]{0,30}")
# The browser needs the modifiers for its shortcuts, Escape cancels a change, and Caps Lock does not report its release.
_RESERVED = re.compile(r"Escape|CapsLock|(Control|Alt|Meta|OS)(Left|Right)?")
_KEY_LABELS = {
    "ArrowUp": "↑",
    "ArrowDown": "↓",
    "ArrowLeft": "←",
    "ArrowRight": "→",
    "ShiftLeft": "Left Shift",
    "ShiftRight": "Right Shift",
    "Minus": "-",
    "Equal": "=",
    "BracketLeft": "[",
    "BracketRight": "]",
    "Backslash": "\\",
    "Semicolon": ";",
    "Quote": "'",
    "Backquote": "`",
    "Comma": ",",
    "Period": ".",
    "Slash": "/",
}


class KeyMapError(ValueError):
    """A key that cannot be used. The message is meant for the user."""


def default_path() -> Path:
    """Where the key maps are kept between runs."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ftc-driver-station" / "keyboard.json"


def input_label(name: str) -> str:
    """An input's name for use in a sentence."""
    return name.upper() if len(name) == 1 else name.replace("dpad", "D-pad").replace("_", " ")


class KeyMaps:
    """The key of each input for gamepads 1 and 2. Without a path nothing is saved."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.maps = {1: dict(DEFAULT_KEYS), 2: dict(DEFAULT_KEYS)}
        # What is printed on a key, for keyboards where that differs from the US layout.
        self._labels: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            saved = json.loads(self.path.read_text("utf-8"))
            maps = {user: _checked(saved["gamepads"][str(user)]) for user in self.maps}
            labels = {str(key): str(label) for key, label in saved.get("labels", {}).items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            log.warning("Ignoring the key maps in %s: %s", self.path, error)
            return
        self.maps, self._labels = maps, labels

    def save(self) -> None:
        if self.path is None:
            return
        data = {"gamepads": {str(user): keys for user, keys in self.maps.items()}, "labels": self._labels}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Replacing the file in one step keeps the old one if this is interrupted.
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
        temporary.replace(self.path)

    def assign(self, user: int, name: str, key: str, printed: str = "") -> str | None:
        """Give an input a key, and return the input that had it before, if any."""
        if name not in INPUT_NAMES:
            raise KeyMapError(f"There is no gamepad input called {name}.")
        if not _KEY.fullmatch(key):
            raise KeyMapError("This key cannot be used.")
        if _RESERVED.fullmatch(key):
            raise KeyMapError(f"{self.label(key)} cannot be used for a gamepad input.")
        if len(printed.strip()) == 1 and not key.startswith("Numpad"):
            self._labels[key] = printed.upper()
        keys = self.maps[user]
        previous = next((other for other, used in keys.items() if used == key and other != name), None)
        if previous:
            del keys[previous]
        keys[name] = key
        return previous

    def clear(self, user: int, name: str) -> None:
        self.maps[user].pop(name, None)

    def reset(self, user: int) -> None:
        self.maps[user] = dict(DEFAULT_KEYS)

    def label(self, key: str) -> str:
        if label := self._labels.get(key) or _KEY_LABELS.get(key):
            return label
        name = re.sub(r"^(Key|Digit)(?=.$)", "", key)
        return re.sub(r"(?<=[a-z])(?=[A-Z0-9])", " ", name)

    def shared(self) -> list[str]:
        """The keys both gamepads use."""
        others = set(self.maps[2].values())
        return [key for key in self.maps[1].values() if key in others]

    def gamepad(self, user: int, held: Collection[str]) -> Gamepad:
        """The gamepad state that the held keys stand for."""
        active = {name for name, key in self.maps[user].items() if key in held}
        packet = Gamepad()
        for name in BUTTONS:
            setattr(packet, name, name in active)
        for name in TRIGGERS:
            setattr(packet, name, float(name in active))
        for axis, (negative, positive) in STICK_AXES.items():
            setattr(packet, axis, float((positive in active) - (negative in active)))
        return packet


def _checked(keys: dict[str, str]) -> dict[str, str]:
    """A key map from a file, which may have been edited by hand."""
    for name, key in keys.items():
        if name not in INPUT_NAMES or not _KEY.fullmatch(key) or _RESERVED.fullmatch(key):
            raise ValueError(f"{name!r} cannot be {key!r}")
    if len(set(keys.values())) < len(keys):
        raise ValueError("a key is used twice for one gamepad")
    return dict(keys)
