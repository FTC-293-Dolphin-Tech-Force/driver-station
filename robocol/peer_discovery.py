from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import ClassVar, Self

from .packet import Packet, PacketError

ROBOCOL_VERSION = 124


class PeerType(IntEnum):
    UNSET = 0
    PEER = 1
    GROUP_OWNER = 2
    NOT_CONNECTED_DUE_TO_PREEXISTING_CONNECTION = 3

    @classmethod
    def _missing_(cls, value: object) -> "PeerType":
        return cls.UNSET


@dataclass
class PeerDiscovery(Packet):
    """The handshake. Its layout predates the common header, so it is fixed at 13 bytes."""

    UID: ClassVar[int] = 3
    _LAYOUT: ClassVar[struct.Struct] = struct.Struct(">BHBBHBHBBx")
    _PAYLOAD_LENGTH: ClassVar[int] = 10

    seq_num: int = 0
    robocol_version: int = ROBOCOL_VERSION
    peer_type: PeerType = PeerType.PEER
    sdk_build_month: int = 9
    sdk_build_year: int = 2026
    sdk_major_version: int = 12
    sdk_minor_version: int = 0

    def serialize(self) -> bytes:
        return self._LAYOUT.pack(
            self.UID,
            self._PAYLOAD_LENGTH,
            self.robocol_version,
            self.peer_type,
            self.seq_num & 0xFFFF,
            self.sdk_build_month,
            self.sdk_build_year,
            self.sdk_major_version,
            self.sdk_minor_version,
        )

    @classmethod
    def deserialize(cls, data: bytes) -> Self:
        if len(data) < cls._LAYOUT.size:
            raise PacketError(f"peer discovery needs {cls._LAYOUT.size} bytes, got {len(data)}")
        uid, _, version, peer_type, seq_num, month, year, major, minor = cls._LAYOUT.unpack_from(data)
        if uid != cls.UID:
            raise PacketError(f"expected packet type {cls.UID}, got {uid}")
        return cls(seq_num, version, PeerType(peer_type), month, year, major, minor)
