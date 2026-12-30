from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import ClassVar, Self

from .packet import Packet


@dataclass
class KeepAlive(Packet):
    UID: ClassVar[int] = 6

    seq_num: int = 0
    id: int = 0

    def serialize(self) -> bytes:
        return self._with_header(struct.pack(">B", self.id & 0xFF))

    @classmethod
    def deserialize(cls, data: bytes) -> Self:
        seq_num, reader = cls._open(data)
        return cls(seq_num, reader.one("B"))
