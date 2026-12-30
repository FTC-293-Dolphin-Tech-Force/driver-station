"""The UDP link to the Robot Controller: discovery, heartbeats, reliable commands and gamepads."""

from __future__ import annotations

import logging
import os
import queue
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from robocol import (
    Command,
    Gamepad,
    Heartbeat,
    Packet,
    PacketError,
    PeerDiscovery,
    PeerType,
    RobotState,
    Telemetry,
    deserialize,
)

from . import commands

log = logging.getLogger(__name__)

ROBOCOL_PORT = 20884
# Control Hub (or a phone's hotspot), then a phone using Wi-Fi Direct.
DEFAULT_ROBOT_ADDRESSES = [("192.168.43.1", ROBOCOL_PORT), ("192.168.49.1", ROBOCOL_PORT)]

# Timings from the SDK's SendOnceRunnable, except discovery and command retries, which are librobocol's.
DISCOVERY_INTERVAL = 0.2
HEARTBEAT_INTERVAL = 0.1
DISCONNECT_TIMEOUT = 2.0
COMMAND_RETRY_INTERVAL = 0.1
COMMAND_MAX_ATTEMPTS = 10
GAMEPAD_REPEAT_INTERVAL = 0.04
GAMEPAD_REST_DURATION = 1.0

_POLL_INTERVAL = 0.005
_OP_MODE_COMMANDS = {commands.INIT_OP_MODE, commands.RUN_OP_MODE}


class LinkError(Exception):
    """The robot is not connected, or did not answer in time. The message is shown to the user."""


class LinkHandler(Protocol):
    """Receives link events on the network thread, with the link's lock held."""

    def on_connect(self) -> None: ...
    def on_disconnect(self) -> None: ...
    def on_robot_state(self, state: RobotState) -> None: ...
    def on_telemetry(self, packet: Telemetry) -> None: ...
    def on_command(self, command: Command) -> None: ...
    def on_command_failed(self, command: Command) -> None: ...
    def on_tick(self, now: float) -> None: ...


@dataclass
class _Pending:
    command: Command
    data: bytes
    last_sent: float
    attempts: int = 1
    acknowledged: threading.Event = field(default_factory=threading.Event)


@dataclass
class _GamepadChannel:
    packet: Gamepad
    changed_at: float
    dirty: bool = True
    last_sent: float = 0.0


@dataclass
class _Waiter:
    response: str
    accept: Callable[[Command], bool]
    replies: queue.SimpleQueue[Command] = field(default_factory=queue.SimpleQueue)


class RobotLink:
    """Owns the socket and its thread. `lock` also guards everything the handler touches."""

    def __init__(
        self,
        handler: LinkHandler,
        robots: list[tuple[str, int]] | None = None,
        bind: tuple[str, int] = ("0.0.0.0", ROBOCOL_PORT),
        discovery: PeerDiscovery | None = None,
    ) -> None:
        self.lock = threading.RLock()
        self.discovery = discovery or PeerDiscovery()
        self.remote: tuple[str, int] | None = None
        self.robot_discovery: PeerDiscovery | None = None
        self.ping_ms: int | None = None

        self._handler = handler
        self._robots = dict(robots or DEFAULT_ROBOT_ADDRESSES)
        self._bind = bind
        self._socket: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()

        self._active = True
        self._refusal: tuple[str, float] | None = None
        self._seq_num = 0
        self._last_timestamp = 0
        self._last_received = 0.0
        self._last_heartbeat = 0.0
        self._last_discovery = 0.0
        self._pending: list[_Pending] = []
        self._recent_commands: deque[tuple[str, int]] = deque(maxlen=32)
        self._waiters: list[_Waiter] = []
        self._request_lock = threading.Lock()
        self._gamepads: dict[int, _GamepadChannel] = {}

    # Lifecycle

    def start(self) -> None:
        """Bind the socket and start the network thread. Raises OSError if the port is taken."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(self._bind)
        except OSError:
            sock.close()
            raise
        sock.setblocking(False)
        self._socket = sock
        self._thread = threading.Thread(target=self._run, name="robot-link", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop the robot if an OpMode may be active, then shut the link down."""
        with self.lock:
            self._stop_and_forget()
        self._stopping.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._socket:
            self._socket.close()

    # State

    @property
    def connected(self) -> bool:
        return self.remote is not None

    @property
    def active(self) -> bool:
        return self._active

    def set_active(self, active: bool) -> None:
        """Connect to, or deliberately disconnect from, the robot."""
        with self.lock:
            if self._active and not active:
                self._stop_and_forget()
                self._disconnect()
            self._active = active

    @property
    def refusal(self) -> str | None:
        """Why the robot is reachable but will not talk to this station, if that is the case."""
        if self._refusal and time.monotonic() - self._refusal[1] < DISCONNECT_TIMEOUT:
            return self._refusal[0]
        return None

    # Sending

    def send_command(self, name: str, extra: str = "") -> _Pending:
        """Send a command and keep retransmitting it until the robot acknowledges it."""
        with self.lock:
            if not self.remote:
                raise LinkError("The robot is not connected.")
            if name in _OP_MODE_COMMANDS:
                # A late retry of an older Init or Run must never undo this one, above all a Stop.
                self._pending = [p for p in self._pending if p.command.name not in _OP_MODE_COMMANDS]
            command = Command(self._next_seq_num(), self._command_timestamp(), False, name, extra)
            try:
                pending = _Pending(command, command.serialize(), time.monotonic())
            except PacketError as error:
                raise LinkError(f"The command is too large to send: {error}.") from error
            log.debug("-> %s %s", name, extra)
            self._pending.append(pending)
            self._transmit(pending.data)
            return pending

    def send_and_confirm(self, name: str, extra: str = "", timeout: float = 2.0) -> None:
        """Send a command and block until the robot acknowledges it."""
        if not self.send_command(name, extra).acknowledged.wait(timeout):
            raise LinkError("The robot did not confirm the command.")

    def request(
        self,
        name: str,
        response: str,
        extra: str = "",
        timeout: float = 3.0,
        accept: Callable[[Command], bool] = lambda _: True,
    ) -> Command:
        """Send a command and block until the matching response command arrives."""
        waiter = _Waiter(response, accept)
        with self._request_lock:
            with self.lock:
                self._waiters.append(waiter)
            try:
                self.send_command(name, extra)
                return waiter.replies.get(timeout=timeout)
            except queue.Empty:
                raise LinkError("The robot did not answer in time.") from None
            finally:
                with self.lock:
                    self._waiters.remove(waiter)

    def set_gamepad(self, packet: Gamepad) -> None:
        """Set the state of the gamepad for `packet.user`. The network thread transmits it."""
        with self.lock:
            now = time.monotonic()
            channel = self._gamepads.get(packet.user)
            if channel is None:
                # A gamepad that was never touched has nothing to tell the robot yet.
                self._gamepads[packet.user] = _GamepadChannel(packet, now, dirty=not packet.at_rest())
            elif not channel.packet.same_input(packet):
                channel.packet = packet
                channel.changed_at = now
                channel.dirty = True

    # Network thread

    def _run(self) -> None:
        assert self._socket
        while not self._stopping.is_set():
            try:
                select.select([self._socket], [], [], _POLL_INTERVAL)
                with self.lock:
                    self._receive()
                    self._tick(time.monotonic())
            except Exception:
                # A bug in one handler must not end the heartbeats without any trace.
                log.exception("Error in the robot link")

    def _receive(self) -> None:
        assert self._socket
        for _ in range(100):
            try:
                data, (host, _) = self._socket.recvfrom(65535)
            except BlockingIOError:
                return
            except OSError as error:
                # Windows reports an unreachable robot here.
                log.debug("receive failed: %s", error)
                return
            if host not in self._robots or not self._active:
                continue
            try:
                packet = deserialize(data)
            except PacketError as error:
                log.warning("Ignoring a malformed packet from %s: %s", host, error)
                continue
            if packet:
                self._handle(packet, host)

    def _handle(self, packet: Packet, host: str) -> None:
        if isinstance(packet, PeerDiscovery):
            self._handle_discovery(packet, host)
        if self.remote is None or self.remote[0] != host:
            return

        self._last_received = time.monotonic()
        if isinstance(packet, Heartbeat):
            if packet.t0:
                robot_time = packet.t2 - packet.t1
                self.ping_ms = max(0, _wall_clock_ms() - packet.t0 - robot_time)
            self._handler.on_robot_state(packet.robot_state)
        elif isinstance(packet, Telemetry):
            self._handler.on_robot_state(packet.robot_state)
            self._handler.on_telemetry(packet)
        elif isinstance(packet, Command):
            self._handle_command(packet)

    def _handle_discovery(self, packet: PeerDiscovery, host: str) -> None:
        if self.remote is not None:
            return
        if packet.robocol_version != self.discovery.robocol_version:
            # The robot answers discovery but then ignores a station with another protocol version.
            self._refuse(f"Robot uses robocol {packet.robocol_version}, not {self.discovery.robocol_version}")
        elif packet.peer_type == PeerType.NOT_CONNECTED_DUE_TO_PREEXISTING_CONNECTION:
            self._refuse("Another driver station is connected")
        elif packet.peer_type == PeerType.PEER:
            log.info("Connected to %s (SDK %d.%d)", host, packet.sdk_major_version, packet.sdk_minor_version)
            self.remote = (host, self._robots[host])
            self.robot_discovery = packet
            self._refusal = None
            self._last_received = time.monotonic()
            self._last_heartbeat = 0.0
            self._handler.on_connect()

    def _refuse(self, reason: str) -> None:
        if self.refusal != reason:
            log.warning("%s", reason)
        self._refusal = (reason, time.monotonic())

    def _handle_command(self, command: Command) -> None:
        if command.acknowledged:
            for pending in self._pending:
                if (pending.command.name, pending.command.timestamp) == (command.name, command.timestamp):
                    self._pending.remove(pending)
                    pending.acknowledged.set()
                    break
            return

        self._transmit(command.acknowledgement().serialize())

        # The robot repeats a command when our acknowledgement is lost.
        identity = (command.name, command.timestamp)
        if identity in self._recent_commands:
            return
        self._recent_commands.append(identity)

        log.debug("<- %s %s", command.name, command.extra)
        for waiter in self._waiters:
            if waiter.response == command.name and waiter.accept(command):
                waiter.replies.put(command)
        self._handler.on_command(command)

    def _tick(self, now: float) -> None:
        if self.remote and now - self._last_received > DISCONNECT_TIMEOUT:
            log.info("Lost the connection to %s", self.remote[0])
            self._disconnect()

        if self.remote:
            if now - self._last_heartbeat >= HEARTBEAT_INTERVAL:
                self._last_heartbeat = now
                self._send_heartbeat()
            self._retry_commands(now)
            self._send_gamepads(now)
        elif self._active and now - self._last_discovery >= DISCOVERY_INTERVAL:
            self._last_discovery = now
            data = self.discovery.serialize()
            for address in self._robots.items():
                self._send_to(data, address)

        self._handler.on_tick(now)

    def _send_heartbeat(self) -> None:
        self._transmit(
            Heartbeat(
                seq_num=self._next_seq_num(),
                timestamp=time.monotonic_ns(),
                robot_state=RobotState.NOT_STARTED,
                t0=_wall_clock_ms(),
                timezone_id=_TIMEZONE,
            ).serialize()
        )

    def _retry_commands(self, now: float) -> None:
        for pending in list(self._pending):
            if now - pending.last_sent < COMMAND_RETRY_INTERVAL:
                continue
            if pending.attempts >= COMMAND_MAX_ATTEMPTS:
                self._pending.remove(pending)
                log.warning("The robot never acknowledged %s", pending.command.name)
                self._handler.on_command_failed(pending.command)
                continue
            pending.attempts += 1
            pending.last_sent = now
            self._transmit(pending.data)

    def _send_gamepads(self, now: float) -> None:
        """Send changes at once, then keep repeating them.

        UDP drops packets. If only changes were sent, losing the one that says "stick released"
        would leave the robot driving.
        """
        for channel in self._gamepads.values():
            settling = now - channel.changed_at < GAMEPAD_REST_DURATION
            repeat = now - channel.last_sent >= GAMEPAD_REPEAT_INTERVAL and (settling or not channel.packet.at_rest())
            if channel.dirty or (repeat and channel.last_sent):
                channel.packet.seq_num = self._next_seq_num()
                channel.packet.timestamp = _wall_clock_ms()
                channel.dirty = False
                channel.last_sent = now
                self._transmit(channel.packet.serialize())

    def _stop_and_forget(self) -> None:
        """Best-effort stop for when there is no time left to wait for an acknowledgement."""
        if not self.remote:
            return
        for user in self._gamepads:
            self._transmit(Gamepad(seq_num=self._next_seq_num(), user=user, id=-2).serialize())
        stop = Command(self._next_seq_num(), self._command_timestamp(), False, commands.INIT_OP_MODE, commands.STOP_ROBOT)
        for _ in range(3):
            self._transmit(stop.serialize())

    def _disconnect(self) -> None:
        if not self.remote:
            return
        self.remote = None
        self.robot_discovery = None
        self.ping_ms = None
        self._pending.clear()
        self._recent_commands.clear()
        self._gamepads.clear()
        self._handler.on_disconnect()

    def _transmit(self, data: bytes) -> None:
        if self.remote:
            self._send_to(data, self.remote)

    def _send_to(self, data: bytes, address: tuple[str, int]) -> None:
        if not self._socket:
            return
        try:
            self._socket.sendto(data, address)
        except OSError as error:
            # Expected while the computer is not on the robot's Wi-Fi.
            log.debug("send to %s failed: %s", address, error)

    def _next_seq_num(self) -> int:
        self._seq_num = (self._seq_num + 1) & 0xFFFF
        return self._seq_num

    def _command_timestamp(self) -> int:
        """Commands are identified by name and timestamp, so two must never share one."""
        self._last_timestamp = max(self._last_timestamp + 1, time.time_ns())
        return self._last_timestamp


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


def _local_timezone() -> str:
    """The IANA timezone name. The robot sets its clock and timezone from ours."""
    try:
        with open("/etc/timezone", encoding="utf-8") as file:
            return file.read().strip() or "GMT"
    except OSError:
        pass
    try:
        path = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in path:
            return path.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    # Java understands "GMT-04:00". This loses daylight saving rules but keeps the clock right.
    offset = time.localtime().tm_gmtoff // 60
    return f"GMT{'-' if offset < 0 else '+'}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}"


_TIMEZONE = _local_timezone()
