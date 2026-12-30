"""Python port of librobocol, the FIRST Tech Challenge Driver Station <-> Robot Controller protocol.

Ported from https://github.com/Epiteugma/librobocol (MIT, see THIRD_PARTY_LICENSES.md).
This package only encodes and decodes packets. It opens no sockets and needs only the standard library.
"""

from .command import Command
from .gamepad import Gamepad, GamepadID, GamepadType, LegacyGamepadType
from .heartbeat import Heartbeat
from .keep_alive import KeepAlive
from .packet import Packet, PacketError
from .peer_discovery import PeerDiscovery, PeerType
from .serialization import deserialize
from .telemetry import Telemetry
from .types import RobotState

__all__ = [
    "Command",
    "Gamepad",
    "GamepadID",
    "GamepadType",
    "Heartbeat",
    "KeepAlive",
    "LegacyGamepadType",
    "Packet",
    "PacketError",
    "PeerDiscovery",
    "PeerType",
    "RobotState",
    "Telemetry",
    "deserialize",
]
