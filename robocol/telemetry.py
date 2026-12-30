from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import ClassVar, Self

from .packet import Packet, PacketError, encode_text
from .types import RobotState


@dataclass
class Telemetry(Packet):
    UID: ClassVar[int] = 5
    MAX_ENTRIES: ClassVar[int] = 255

    seq_num: int = 0
    timestamp: int = 0  # milliseconds
    is_sorted: bool = False
    robot_state: RobotState = RobotState.UNKNOWN
    tag: str = ""
    data_strings: dict[str, str] = field(default_factory=dict)
    data_numbers: dict[str, float] = field(default_factory=dict)

    def serialize(self) -> bytes:
        for entries in (self.data_strings, self.data_numbers):
            if len(entries) > self.MAX_ENTRIES:
                raise PacketError(f"telemetry holds at most {self.MAX_ENTRIES} entries of each kind")

        parts = [
            struct.pack(">qBb", self.timestamp, self.is_sorted, self.robot_state),
            encode_text(self.tag, "B", "telemetry tag"),
            struct.pack(">B", len(self.data_strings)),
        ]
        for key, value in self.data_strings.items():
            parts.append(encode_text(key, "H", "telemetry key"))
            parts.append(encode_text(value, "H", "telemetry value"))

        parts.append(struct.pack(">B", len(self.data_numbers)))
        for key, number in self.data_numbers.items():
            parts.append(encode_text(key, "H", "telemetry key"))
            parts.append(struct.pack(">f", number))

        return self._with_header(b"".join(parts))

    @classmethod
    def deserialize(cls, data: bytes) -> Self:
        seq_num, reader = cls._open(data)
        timestamp, is_sorted, state, tag_length = reader.unpack("qBbB")
        packet = cls(seq_num, timestamp, bool(is_sorted), RobotState(state), reader.text(tag_length))

        for _ in range(reader.one("B")):
            key = reader.text(reader.one("H"))
            packet.data_strings[key] = reader.text(reader.one("H"))

        for _ in range(reader.one("B")):
            key = reader.text(reader.one("H"))
            packet.data_numbers[key] = reader.one("f")

        return packet
