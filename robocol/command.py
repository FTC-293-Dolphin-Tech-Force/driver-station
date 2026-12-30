from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any, ClassVar, Self

from .packet import Packet, encode_text


@dataclass
class Command(Packet):
    """A named, acknowledged message. `extra` is free-form text, usually JSON.

    Unlike librobocol, `extra` stays a string: an OpMode called "123" or "true" must not
    turn into a number or a boolean. Call `json()` for commands that carry JSON.
    """

    UID: ClassVar[int] = 4

    seq_num: int = 0
    timestamp: int = 0
    acknowledged: bool = False
    name: str = ""
    extra: str = ""

    def json(self) -> Any:
        return json.loads(self.extra)

    def acknowledgement(self) -> "Command":
        """The reply that tells the sender to stop retransmitting this command."""
        return Command(self.seq_num, self.timestamp, True, self.name)

    def serialize(self) -> bytes:
        payload = struct.pack(">qB", self.timestamp, self.acknowledged)
        payload += encode_text(self.name, "H", "command name")
        if not self.acknowledged:
            payload += encode_text(self.extra, "H", "command data")
        return self._with_header(payload)

    @classmethod
    def deserialize(cls, data: bytes) -> Self:
        seq_num, reader = cls._open(data)
        timestamp, acknowledged, name_length = reader.unpack("qBH")
        name = reader.text(name_length)
        extra = "" if acknowledged else reader.text(reader.one("H"))
        return cls(seq_num, timestamp, bool(acknowledged), name, extra)
