from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import ClassVar, Self

from .packet import Packet, encode_text
from .types import RobotState


@dataclass
class Heartbeat(Packet):
    """Keeps the link alive. The robot echoes it with its own state and clock.

    t0 is when the station sent it, t1 when the robot received it and t2 when the robot
    replied, all in wall-clock milliseconds.
    """

    UID: ClassVar[int] = 1

    seq_num: int = 0
    timestamp: int = 0  # nanoseconds
    robot_state: RobotState = RobotState.NOT_STARTED
    t0: int = 0
    t1: int = 0
    t2: int = 0
    timezone_id: str = ""

    def serialize(self) -> bytes:
        fixed = struct.pack(">qbqqq", self.timestamp, self.robot_state, self.t0, self.t1, self.t2)
        return self._with_header(fixed + encode_text(self.timezone_id, "B", "timezone id"))

    @classmethod
    def deserialize(cls, data: bytes) -> Self:
        seq_num, reader = cls._open(data)
        timestamp, state, t0, t1, t2, timezone_length = reader.unpack("qbqqqB")
        return cls(seq_num, timestamp, RobotState(state), t0, t1, t2, reader.text(timezone_length))
