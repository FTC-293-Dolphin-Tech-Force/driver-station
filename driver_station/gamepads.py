"""Reads controllers and the keyboard, assigns them to drivers and plays rumble."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from robocol import Gamepad, GamepadID, GamepadType

from .keymap import STICK_AXES, KeyMaps, input_label
from .rumble import RumbleEffect, RumbleStep
from .station import Station

log = logging.getLogger(__name__)

POLL_INTERVAL = 0.01
DEADZONE = 0.1
# The browser repeats held keys every 100 ms. Silence means the tab froze or lost focus.
KEYBOARD_TIMEOUT = 0.5
RUMBLE_REFRESH = 0.5
BIND_BUTTONS = {1: "a", 2: "b"}
# A short buzz tells the driver which controller was bound.
BIND_RUMBLE = RumbleStep(160, 160, 250)


@dataclass(frozen=True)
class Reading:
    """What one physical controller reports right now."""

    name: str
    packet: Gamepad


class Backend(Protocol):
    def poll(self) -> dict[int, Reading]: ...
    def rumble(self, device: int, large: float, small: float, duration_ms: int) -> None: ...


@dataclass
class Slot:
    """Who controls one driver's gamepad."""

    device: int | None = None
    name: str = ""
    keyboard: bool = False
    # Hides the bind combination from the robot until its buttons are released.
    bind_lock: bool = False
    rumble_sent: tuple[int, int] = (0, 0)
    rumble_sent_at: float = 0.0


@dataclass
class _Keyboard:
    keys: frozenset[str] = frozenset()
    received_at: float = 0.0
    sequence: dict[str, int] = field(default_factory=dict)


class GamepadManager:
    def __init__(self, station: Station, backend: Backend | None = None, key_maps: KeyMaps | None = None) -> None:
        self.slots = {1: Slot(), 2: Slot()}
        self.key_maps = key_maps or KeyMaps()
        self._station = station
        self._backend = backend
        self._keyboard = _Keyboard()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="gamepads", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        if self._backend is None:
            try:
                # SDL must be initialised and polled on the same thread.
                self._backend = PygameBackend()
            except Exception as error:
                log.exception("Controllers are unavailable")
                self._station.notify(f"Controllers are unavailable: {error}", "error", duration=15)
        while True:
            try:
                self.poll(time.monotonic())
            except Exception:
                log.exception("Error while reading gamepads")
                time.sleep(0.5)
            time.sleep(POLL_INTERVAL)

    # Keyboard

    def set_keyboard(self, user: int, enabled: bool) -> None:
        with self._station.lock:
            self._keyboard.keys = frozenset()
            slot = self.slots[user]
            slot.keyboard = enabled
            if enabled:
                slot.device = None
                slot.name = ""
            text = f"Gamepad {user}: keyboard {'on' if enabled else 'off'}."
            self._station.notify(f"{text} {self._separate_keyboards(user)}".strip())

    def _separate_keyboards(self, user: int) -> str:
        """Make sure that no key drives both gamepads: if they share keys, only `user` keeps the keyboard."""
        other = 3 - user
        shared = self.key_maps.shared()
        if not (self.slots[user].keyboard and self.slots[other].keyboard and shared):
            return ""
        self.slots[other].keyboard = False
        names = ", ".join(self.key_maps.label(key) for key in shared[:3])
        more = f" and {len(shared) - 3} more" if len(shared) > 3 else ""
        return f"Gamepad {other}: keyboard off, because both use {names}{more}."

    def assign_key(self, user: int, name: str, key: str, printed: str = "") -> str:
        """Give a gamepad input a key, and describe what changed."""
        with self._station.lock:
            previous = self.key_maps.assign(user, name, key, printed)
            text = f"Gamepad {user}: {self.key_maps.label(key)} is now {input_label(name)}."
            if previous:
                text += f" The {input_label(previous)} input no longer has a key."
            return self._key_maps_changed(user, text)

    def clear_key(self, user: int, name: str) -> str:
        with self._station.lock:
            self.key_maps.clear(user, name)
            return self._key_maps_changed(user, f"Gamepad {user}: the {input_label(name)} input no longer has a key.")

    def reset_keys(self, user: int) -> str:
        with self._station.lock:
            self.key_maps.reset(user)
            return self._key_maps_changed(user, f"Gamepad {user} has the default keys again.")

    def _key_maps_changed(self, user: int, text: str) -> str:
        parts = [text, self._separate_keyboards(user)]
        try:
            self.key_maps.save()
        except OSError as error:
            log.warning("Cannot save the key maps: %s", error)
            parts.append(f"This could not be saved, so it lasts only until you quit: {error.strerror}.")
        return " ".join(filter(None, parts))

    def set_keys(self, client: str, sequence: int, keys: list[str]) -> None:
        """Update the held keys. Requests can overtake each other, so older ones are dropped."""
        with self._station.lock:
            if sequence <= self._keyboard.sequence.get(client, -1):
                return
            self._keyboard.sequence = {client: sequence}
            self._keyboard.keys = frozenset(keys)
            self._keyboard.received_at = time.monotonic()

    def _keyboard_packet(self, user: int, now: float) -> Gamepad:
        silent = now - self._keyboard.received_at > KEYBOARD_TIMEOUT
        return self.key_maps.gamepad(user, () if silent else self._keyboard.keys)

    # Polling

    def poll(self, now: float) -> None:
        """Read every device once and hand each driver's gamepad to the link."""
        readings = self._backend.poll() if self._backend else {}
        with self._station.lock:
            self._bind(readings, now)
            for user, slot in self.slots.items():
                self._station.link.set_gamepad(self._packet_for(user, slot, readings, now))
            rumbles = [r for user, slot in self.slots.items() if (r := self._next_rumble(user, slot, now))]
        for rumble in rumbles:
            assert self._backend
            self._backend.rumble(*rumble)

    def _bind(self, readings: dict[int, Reading], now: float) -> None:
        for device, reading in readings.items():
            if not reading.packet.start:
                continue
            for user, button in BIND_BUTTONS.items():
                if not getattr(reading.packet, button):
                    continue
                slot = self.slots[user]
                if slot.device != device:
                    for other in self.slots.values():
                        if other.device == device:
                            other.device = None
                    slot.device = device
                    slot.name = reading.name
                    slot.keyboard = False
                    self._station.notify(f"Gamepad {user}: {reading.name}")
                    slot.rumble_sent = (0, 0)
                    self._station.rumble.play(RumbleEffect(user, (BIND_RUMBLE,)), now)
                slot.bind_lock = True
                break

    def _packet_for(self, user: int, slot: Slot, readings: dict[int, Reading], now: float) -> Gamepad:
        if slot.keyboard:
            return replace(self._keyboard_packet(user, now), user=user, id=GamepadID.SYNTHETIC)

        reading = readings.get(slot.device) if slot.device is not None else None
        if reading is None:
            if slot.device is not None:
                slot.device = None
                self._station.notify(f"Gamepad {user} was disconnected", "error")
            return Gamepad(user=user, id=GamepadID.SYNTHETIC)

        packet = replace(reading.packet, user=user, id=slot.device)
        for axis in STICK_AXES:
            setattr(packet, axis, _clean_stick(getattr(packet, axis)))
        if slot.bind_lock:
            button = BIND_BUTTONS[user]
            if packet.start or getattr(packet, button):
                packet.start = False
                setattr(packet, button, False)
            else:
                slot.bind_lock = False
        return packet

    def _next_rumble(self, user: int, slot: Slot, now: float) -> tuple[int, float, float, int] | None:
        """Send a level when it changes and refresh it while it holds.

        Each request lasts only a little longer than the refresh interval, so a controller
        falls silent by itself if this program dies.
        """
        level = self._station.rumble.level(user, now)
        if slot.device is None or self._backend is None:
            return None
        holding = level == (0, 0) or now - slot.rumble_sent_at < RUMBLE_REFRESH
        if level == slot.rumble_sent and holding:
            return None
        slot.rumble_sent = level
        slot.rumble_sent_at = now
        return slot.device, level[0] / 255, level[1] / 255, int(RUMBLE_REFRESH * 2000)


def _clean_stick(value: float) -> float:
    return 0.0 if abs(value) < DEADZONE else max(-1.0, min(1.0, value))


class PygameBackend:
    """Reads controllers through SDL, whose database gives them all the Xbox layout."""

    def __init__(self) -> None:
        # No window is ever opened, so SDL has to accept input without having focus.
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

        import pygame
        from pygame._sdl2 import controller

        self._pygame = pygame
        self._controller = controller
        pygame.display.init()
        pygame.joystick.init()
        controller.init()

        self._buttons = {
            "a": pygame.CONTROLLER_BUTTON_A,
            "b": pygame.CONTROLLER_BUTTON_B,
            "x": pygame.CONTROLLER_BUTTON_X,
            "y": pygame.CONTROLLER_BUTTON_Y,
            "back": pygame.CONTROLLER_BUTTON_BACK,
            "guide": pygame.CONTROLLER_BUTTON_GUIDE,
            "start": pygame.CONTROLLER_BUTTON_START,
            "left_stick_button": pygame.CONTROLLER_BUTTON_LEFTSTICK,
            "right_stick_button": pygame.CONTROLLER_BUTTON_RIGHTSTICK,
            "left_bumper": pygame.CONTROLLER_BUTTON_LEFTSHOULDER,
            "right_bumper": pygame.CONTROLLER_BUTTON_RIGHTSHOULDER,
            "dpad_up": pygame.CONTROLLER_BUTTON_DPAD_UP,
            "dpad_down": pygame.CONTROLLER_BUTTON_DPAD_DOWN,
            "dpad_left": pygame.CONTROLLER_BUTTON_DPAD_LEFT,
            "dpad_right": pygame.CONTROLLER_BUTTON_DPAD_RIGHT,
        }
        self._axes = {
            "left_stick_x": pygame.CONTROLLER_AXIS_LEFTX,
            "left_stick_y": pygame.CONTROLLER_AXIS_LEFTY,
            "right_stick_x": pygame.CONTROLLER_AXIS_RIGHTX,
            "right_stick_y": pygame.CONTROLLER_AXIS_RIGHTY,
            "left_trigger": pygame.CONTROLLER_AXIS_TRIGGERLEFT,
            "right_trigger": pygame.CONTROLLER_AXIS_TRIGGERRIGHT,
        }
        self._devices: dict[int, Any] = {}

    def poll(self) -> dict[int, Reading]:
        for event in self._pygame.event.get():
            if event.type == self._pygame.JOYDEVICEADDED:
                self._open(event.device_index)
            elif event.type == self._pygame.JOYDEVICEREMOVED:
                self._devices.pop(event.instance_id, None)
        return {device: self._read(pad) for device, pad in self._devices.items() if pad.attached()}

    def _open(self, index: int) -> None:
        if not self._controller.is_controller(index):
            name = self._pygame.joystick.Joystick(index).get_name()
            log.warning("%s has no known button layout. Set SDL_GAMECONTROLLERCONFIG to add one.", name)
            return
        pad = self._controller.Controller(index)
        device = pad.as_joystick().get_instance_id()
        self._devices[device] = pad
        log.info("Found controller %d: %s", device, pad.name)

    def _read(self, pad: Any) -> Reading:
        packet = Gamepad(type=_guess_type(pad.name))
        for name, button in self._buttons.items():
            setattr(packet, name, bool(pad.get_button(button)))
        for name, axis in self._axes.items():
            setattr(packet, name, max(-1.0, pad.get_axis(axis) / 32767))
        return Reading(pad.name, packet)

    def rumble(self, device: int, large: float, small: float, duration_ms: int) -> None:
        if pad := self._devices.get(device):
            pad.rumble(large, small, duration_ms)


def _guess_type(name: str) -> GamepadType:
    name = name.lower()
    if any(word in name for word in ("ps4", "ps5", "dualshock", "dualsense", "playstation")):
        return GamepadType.SONY_PS4
    if "f310" in name:
        return GamepadType.LOGITECH_F310
    if "xbox" in name or "x-box" in name:
        return GamepadType.XBOX_360
    return GamepadType.UNKNOWN
