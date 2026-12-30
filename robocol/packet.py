"""Shared header handling and big-endian read/write helpers (librobocol's packet.ts and bufferUtils.ts)."""

from __future__ import annotations

import struct
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Self

HEADER_LENGTH = 5
_HEADER = struct.Struct(">BHH")

# The SDK stores the payload length in a signed Java short.
MAX_PAYLOAD_LENGTH = 0x7FFF


class PacketError(ValueError):
    """The bytes are not a valid robocol packet, or the packet cannot be encoded."""


class Reader:
    """Sequential big-endian reader that raises PacketError instead of running off the end."""

    def __init__(self, data: bytes, offset: int = 0) -> None:
        self._data = data
        self._offset = offset

    def unpack(self, fmt: str) -> tuple[Any, ...]:
        try:
            values = struct.unpack_from(">" + fmt, self._data, self._offset)
        except struct.error as error:
            raise PacketError(f"packet too short: {error}") from error
        self._offset += struct.calcsize(">" + fmt)
        return values

    def one(self, fmt: str) -> Any:
        return self.unpack(fmt)[0]

    def text(self, length: int) -> str:
        end = self._offset + length
        if end > len(self._data):
            raise PacketError(f"packet too short: expected {length} more bytes of text")
        raw = self._data[self._offset : end]
        self._offset = end
        return raw.decode("utf-8", errors="replace")


class Packet(ABC):
    UID: ClassVar[int]

    seq_num: int

    @abstractmethod
    def serialize(self) -> bytes: ...

    @classmethod
    @abstractmethod
    def deserialize(cls, data: bytes) -> Self: ...

    def _with_header(self, payload: bytes) -> bytes:
        if len(payload) > MAX_PAYLOAD_LENGTH:
            raise PacketError(f"payload is {len(payload)} bytes, the maximum is {MAX_PAYLOAD_LENGTH}")
        return _HEADER.pack(self.UID, len(payload), self.seq_num & 0xFFFF) + payload

    @classmethod
    def _open(cls, data: bytes) -> tuple[int, Reader]:
        """Return the sequence number and a reader positioned at the payload."""
        if len(data) < HEADER_LENGTH:
            raise PacketError(f"packet of {len(data)} bytes is shorter than the header")
        uid, _, seq_num = _HEADER.unpack_from(data)
        if uid != cls.UID:
            raise PacketError(f"expected packet type {cls.UID}, got {uid}")
        return seq_num, Reader(data, HEADER_LENGTH)


def encode_text(text: str, length_format: str, what: str) -> bytes:
    """Encode text as UTF-8 behind a length prefix of the given struct format."""
    raw = text.encode("utf-8")
    try:
        return struct.pack(">" + length_format, len(raw)) + raw
    except struct.error as error:
        raise PacketError(f"{what} is too long: {len(raw)} bytes") from error
