from __future__ import annotations

from .command import Command
from .gamepad import Gamepad
from .heartbeat import Heartbeat
from .keep_alive import KeepAlive
from .packet import Packet
from .peer_discovery import PeerDiscovery
from .telemetry import Telemetry

_PACKET_TYPES: dict[int, type[Packet]] = {
    packet_type.UID: packet_type
    for packet_type in (Heartbeat, Gamepad, PeerDiscovery, Command, Telemetry, KeepAlive)
}


def deserialize(data: bytes) -> Packet | None:
    """Decode a datagram. Returns None for an unknown packet type, raises PacketError if malformed."""
    packet_type = _PACKET_TYPES.get(data[0]) if data else None
    return packet_type.deserialize(data) if packet_type else None
