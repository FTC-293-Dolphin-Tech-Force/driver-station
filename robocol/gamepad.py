from __future__ import annotations

import struct
from dataclasses import dataclass, replace
from enum import IntEnum
from typing import ClassVar, Self

from .packet import Packet


class GamepadType(IntEnum):
    UNKNOWN = 0
    LOGITECH_F310 = 1
    XBOX_360 = 2
    SONY_PS4 = 3
    SONY_PS4_SUPPORTED_BY_KERNEL = 4


class LegacyGamepadType(IntEnum):
    UNKNOWN = 0
    LOGITECH_F310 = 1
    XBOX_360 = 2
    SONY_PS4 = 3


class GamepadID(IntEnum):
    SYNTHETIC = -2
    UNASSIGNED = -1


def to_legacy_type(gamepad_type: GamepadType) -> LegacyGamepadType:
    if gamepad_type == GamepadType.SONY_PS4_SUPPORTED_BY_KERNEL:
        return LegacyGamepadType.SONY_PS4
    return LegacyGamepadType(gamepad_type)


# Bit position of each button in the packed button field, lowest bit first.
_BUTTON_BITS = (
    "right_bumper",
    "left_bumper",
    "back",
    "start",
    "guide",
    "y",
    "x",
    "b",
    "a",
    "dpad_right",
    "dpad_left",
    "dpad_down",
    "dpad_up",
    "right_stick_button",
    "left_stick_button",
    "touchpad",
    "touchpad_finger_2",
    "touchpad_finger_1",
)

BUTTONS = tuple(reversed(_BUTTON_BITS))
AXES = ("left_stick_x", "left_stick_y", "right_stick_x", "right_stick_y", "left_trigger", "right_trigger")


@dataclass
class Gamepad(Packet):
    """One controller's state. PlayStation names map as a=cross, b=circle, x=square, y=triangle."""

    UID: ClassVar[int] = 2

    seq_num: int = 0
    version: int = 5
    id: int = GamepadID.UNASSIGNED
    timestamp: int = 0  # milliseconds
    user: int = -1  # 1 or 2 once assigned to a driver
    type: GamepadType = GamepadType.UNKNOWN

    # -1 to 1, with up and left negative
    left_stick_x: float = 0.0
    left_stick_y: float = 0.0
    right_stick_x: float = 0.0
    right_stick_y: float = 0.0
    # 0 to 1
    left_trigger: float = 0.0
    right_trigger: float = 0.0

    dpad_up: bool = False
    dpad_down: bool = False
    dpad_left: bool = False
    dpad_right: bool = False
    a: bool = False
    b: bool = False
    x: bool = False
    y: bool = False
    guide: bool = False
    start: bool = False
    back: bool = False
    left_bumper: bool = False
    right_bumper: bool = False
    left_stick_button: bool = False
    right_stick_button: bool = False

    touchpad: bool = False
    touchpad_finger_1: bool = False
    touchpad_finger_2: bool = False
    touchpad_finger_1_x: float = 0.0
    touchpad_finger_1_y: float = 0.0
    touchpad_finger_2_x: float = 0.0
    touchpad_finger_2_y: float = 0.0

    def at_rest(self) -> bool:
        """True when nothing is pressed or deflected."""
        return not any(getattr(self, name) for name in AXES + BUTTONS)

    def same_input(self, other: "Gamepad") -> bool:
        """True when the two packets differ only in bookkeeping (sequence number and time)."""
        return replace(self, seq_num=0, timestamp=0) == replace(other, seq_num=0, timestamp=0)

    def serialize(self) -> bytes:
        buttons = sum(1 << bit for bit, name in enumerate(_BUTTON_BITS) if getattr(self, name))
        # The payload always has the version 5 size. Fields newer than `version` stay zero.
        payload = bytearray(60)
        struct.pack_into(">B", payload, 0, self.version)
        if self.version >= 1:
            axes = (getattr(self, name) for name in AXES)
            struct.pack_into(">iq6fi", payload, 1, self.id, self.timestamp, *axes, buttons)
        if self.version >= 2:
            struct.pack_into(">b", payload, 41, self.user)
        if self.version >= 3:
            struct.pack_into(">B", payload, 42, to_legacy_type(self.type))
        if self.version >= 4:
            struct.pack_into(">B", payload, 43, self.type)
        if self.version >= 5:
            struct.pack_into(
                ">4f",
                payload,
                44,
                self.touchpad_finger_1_x,
                self.touchpad_finger_1_y,
                self.touchpad_finger_2_x,
                self.touchpad_finger_2_y,
            )
        return self._with_header(bytes(payload))

    @classmethod
    def deserialize(cls, data: bytes) -> Self:
        seq_num, reader = cls._open(data)
        packet = cls(seq_num=seq_num, version=reader.one("B"))

        if packet.version >= 1:
            packet.id, packet.timestamp, *axes, buttons = reader.unpack("iq6fi")
            for name, value in zip(AXES, axes):
                setattr(packet, name, value)
            for bit, name in enumerate(_BUTTON_BITS):
                setattr(packet, name, bool(buttons & (1 << bit)))
        if packet.version >= 2:
            packet.user = reader.one("b")
        if packet.version >= 3:
            packet.type = _gamepad_type(reader.one("B"), GamepadType.UNKNOWN)
        if packet.version >= 4:
            packet.type = _gamepad_type(reader.one("B"), packet.type)
        if packet.version >= 5:
            (
                packet.touchpad_finger_1_x,
                packet.touchpad_finger_1_y,
                packet.touchpad_finger_2_x,
                packet.touchpad_finger_2_y,
            ) = reader.unpack("4f")
        return packet


def _gamepad_type(value: int, fallback: GamepadType) -> GamepadType:
    try:
        return GamepadType(value)
    except ValueError:
        return fallback
