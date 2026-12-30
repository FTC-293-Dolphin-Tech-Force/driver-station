"""The driver station itself: robot state, OpMode control, the match timer and safety rules."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from robocol import Command, PeerDiscovery, RobotState, Telemetry

from . import commands
from .link import LinkError, RobotLink
from .match_timer import AUTONOMOUS, TELEOP, MatchTimer, Phase
from .rumble import RumblePlayer, parse_rumble_effect
from .telemetry import TelemetryHistory, display_text

log = logging.getLogger(__name__)

# How long an OpMode may keep going with no station window open. Long enough to reload the page.
WINDOW_CLOSED_TIMEOUT = 3.0
NOTICE_DURATION = 5.0


@dataclass(frozen=True)
class OpMode:
    name: str
    flavor: str
    group: str = ""
    auto_transition: str | None = None


@dataclass(frozen=True)
class Notice:
    text: str
    level: str  # "info" or "error"
    expires_at: float


class Station:
    """All state is guarded by `lock`, which is the link's lock."""

    def __init__(
        self,
        robots: list[tuple[str, int]] | None = None,
        bind: tuple[str, int] | None = None,
        discovery: PeerDiscovery | None = None,
    ) -> None:
        self.link = RobotLink(self, robots, **({"bind": bind} if bind else {}), discovery=discovery)
        self.lock = self.link.lock

        self.timer = MatchTimer()
        self.rumble = RumblePlayer()
        self.history = TelemetryHistory()

        self.robot_state = RobotState.UNKNOWN
        self.battery: float | None = None
        self.op_modes: list[OpMode] = []
        self.active_op_mode = commands.STOP_ROBOT
        self.running = False  # True once started, False while only initialised
        self.selected = ""
        self.queued = ""

        self.configurations: list[dict[str, Any]] = []
        self.active_configuration: dict[str, Any] | None = None
        self.device_types: dict[str, dict[str, Any]] = {}

        self.telemetry = ""
        self.system_message = ""
        self.system_message_is_error = False
        self.stack_trace = ""
        self.notice: Notice | None = None

        self._windows = 0
        self._windows_gone_since: float | None = time.monotonic()

    # What the user can do

    @property
    def op_mode_active(self) -> bool:
        return self.active_op_mode != commands.STOP_ROBOT

    @property
    def can_init(self) -> bool:
        return self._ready and not self.op_mode_active and self.find_op_mode(self.selected) is not None

    @property
    def can_start(self) -> bool:
        return self._ready and self.op_mode_active and not self.running

    @property
    def can_stop(self) -> bool:
        """Deliberately lenient: Stop is available whenever the robot might be doing something."""
        return self.link.connected and self.op_mode_active

    @property
    def can_queue(self) -> bool:
        op_mode = self.find_op_mode(self.selected)
        return op_mode is not None and op_mode.flavor == AUTONOMOUS

    @property
    def _ready(self) -> bool:
        return self.link.connected and self.robot_state == RobotState.RUNNING

    def find_op_mode(self, name: str) -> OpMode | None:
        return next((op_mode for op_mode in self.op_modes if op_mode.name == name), None)

    def op_modes_of(self, flavor: str) -> list[OpMode]:
        matching = [op_mode for op_mode in self.op_modes if op_mode.flavor == flavor]
        return sorted(matching, key=lambda op_mode: (op_mode.group.casefold(), op_mode.name.casefold()))

    def select(self, name: str) -> None:
        with self.lock:
            self.selected = name
            op_mode = self.find_op_mode(name)
            follow_up = op_mode.auto_transition if op_mode and op_mode.flavor == AUTONOMOUS else None
            self.queued = follow_up if follow_up and self.find_op_mode(follow_up) else ""

    def queue(self, name: str) -> None:
        with self.lock:
            self.queued = name if self.can_queue else ""

    def init(self) -> None:
        with self.lock:
            if self.can_init:
                self.link.send_command(commands.INIT_OP_MODE, self.selected)

    def start(self) -> None:
        with self.lock:
            if self.can_start:
                self.link.send_command(commands.RUN_OP_MODE, self.active_op_mode)

    def stop(self) -> None:
        with self.lock:
            # Before the robot confirms, so the timer cannot start a queued OpMode in between.
            self.timer.reset()
            self.rumble.stop_all()
            if self.link.connected:
                self.link.send_command(commands.INIT_OP_MODE, commands.STOP_ROBOT)

    def restart_robot(self) -> None:
        with self.lock:
            self.timer.reset()
            self.link.send_command(commands.RESTART_ROBOT)

    def notify(self, text: str, level: str = "info", duration: float = NOTICE_DURATION) -> None:
        with self.lock:
            self.notice = Notice(text, level, time.monotonic() + duration)

    def current_notice(self) -> Notice | None:
        return self.notice if self.notice and time.monotonic() < self.notice.expires_at else None

    # Open windows

    def window_opened(self) -> None:
        with self.lock:
            self._windows += 1
            self._windows_gone_since = None

    def window_closed(self) -> None:
        with self.lock:
            self._windows -= 1
            if self._windows == 0:
                self._windows_gone_since = time.monotonic()

    # Link events, called with the lock held

    def on_connect(self) -> None:
        for name in (
            commands.REQUEST_ACTIVE_CONFIG,
            commands.REQUEST_CONFIGURATIONS,
            commands.REQUEST_USER_DEVICE_TYPES,
            commands.REQUEST_OP_MODE_LIST,
        ):
            self.link.send_command(name)

    def on_disconnect(self) -> None:
        self.robot_state = RobotState.UNKNOWN
        self.battery = None
        self.active_op_mode = commands.STOP_ROBOT
        self.running = False
        self.system_message = ""
        self.timer.reset()
        self.rumble.stop_all()

    def on_robot_state(self, state: RobotState) -> None:
        self.robot_state = state

    def on_telemetry(self, packet: Telemetry) -> None:
        if packet.tag == commands.SYSTEM_NONE_KEY:
            self.system_message = ""
            return
        if packet.tag in (commands.SYSTEM_ERROR_KEY, commands.SYSTEM_WARNING_KEY):
            self.system_message = packet.data_strings.get(packet.tag, "")
            self.system_message_is_error = packet.tag == commands.SYSTEM_ERROR_KEY
            return

        if (battery := packet.data_strings.get(commands.BATTERY_LEVEL_KEY)) is not None:
            try:
                self.battery = float(battery)
            except ValueError:
                self.battery = None  # "$no$voltage$sensor$"
        # The robot also sends the battery on its own. That must not blank the OpMode's telemetry.
        if packet.tag == commands.BATTERY_LEVEL_KEY:
            return

        self.telemetry = display_text(packet)
        self.history.add(packet, time.time())

    def on_command_failed(self, command: Command) -> None:
        self.notify(f"The robot did not respond to {command.name}", "error")

    def on_command(self, command: Command) -> None:
        try:
            self._handle_command(command)
        except (ValueError, KeyError, TypeError, AttributeError):
            log.exception("Could not understand %s: %.200s", command.name, command.extra)

    def _handle_command(self, command: Command) -> None:
        match command.name:
            case commands.NOTIFY_OP_MODE_LIST:
                self.op_modes = [
                    OpMode(entry["name"], entry["flavor"], entry.get("group") or "", entry.get("autoTransition"))
                    for entry in command.json()
                ]
                if self.selected and not self.find_op_mode(self.selected):
                    self.select("")
            case commands.NOTIFY_INIT_OP_MODE:
                self._op_mode_initialised(command.extra)
            case commands.NOTIFY_RUN_OP_MODE:
                self.active_op_mode = command.extra
                self.running = True
                op_mode = self.find_op_mode(command.extra)
                self.timer.op_mode_started(op_mode.flavor if op_mode else "", time.monotonic())
            case commands.NOTIFY_ROBOT_STATE:
                self.robot_state = RobotState(int(command.extra))
            case commands.REQUEST_CONFIGURATIONS_RESP:
                self.configurations = command.json()
            case commands.NOTIFY_ACTIVE_CONFIGURATION:
                self.active_configuration = command.json()
            case commands.NOTIFY_USER_DEVICE_LIST:
                self.device_types = {device["xmlTag"]: device for device in command.json() if device.get("xmlTag")}
            case commands.SHOW_STACKTRACE:
                self.stack_trace = command.extra
            case commands.SHOW_TOAST:
                self.notify(str(command.json()["message"]))
            case commands.SHOW_DIALOG:
                dialog = command.json()
                self.notify(f"{dialog.get('title', '')}: {dialog.get('message', '')}", duration=15)
            case commands.RUMBLE_EFFECT:
                if effect := parse_rumble_effect(command.extra):
                    self.rumble.play(effect, time.monotonic())

    def _op_mode_initialised(self, name: str) -> None:
        self.active_op_mode = name
        self.running = False
        if name == commands.STOP_ROBOT:
            self.rumble.stop_all()
            # Switching from autonomous to TeleOp may pass through the idle OpMode.
            if self.timer.phase is not Phase.TRANSITION:
                self.timer.reset()
        else:
            self.telemetry = ""
            self.stack_trace = ""

    def on_tick(self, now: float) -> None:
        if phase := self.timer.expired(now):
            self._phase_ended(phase, now)
        self._check_windows(now)

    def _phase_ended(self, phase: Phase, now: float) -> None:
        if phase is Phase.AUTONOMOUS and self.timer.run_teleop_after_autonomous and self.queued:
            teleop = self.queued
            self.select(teleop)
            self.link.send_command(commands.INIT_OP_MODE, teleop)
            self.timer.begin(Phase.TRANSITION, now)
        elif phase is Phase.TRANSITION:
            if self.can_start and self.active_op_mode == self.selected:
                self.start()
            else:
                self.notify("TeleOp was not started because it is not initialised", "error")
        else:
            self.stop()

    def _check_windows(self, now: float) -> None:
        """Nobody can press Stop without a window, so an OpMode may not run without one."""
        gone_since = self._windows_gone_since
        if gone_since is None or not self.can_stop or now - gone_since < WINDOW_CLOSED_TIMEOUT:
            return
        log.warning("No driver station window is open, stopping the robot")
        self.notify("The robot was stopped because the driver station window was closed", "error", duration=30)
        self.stop()
        self._windows_gone_since = now  # try again if this stop gets lost

    # Configuration files. These block until the robot answers, so call them without the lock.

    def request_configuration(self, meta: dict[str, Any]) -> str:
        """Fetch a configuration file's XML."""
        return self.link.request(
            commands.REQUEST_PARTICULAR_CONFIGURATION,
            commands.REQUEST_PARTICULAR_CONFIGURATION_RESP,
            json.dumps(meta),
        ).extra

    def save_configuration(self, name: str, xml: str) -> None:
        """Save a configuration on the robot, which also activates it, then restart the robot."""
        self._require_idle()
        meta = json.dumps({"isDirty": True, "location": "LOCAL_STORAGE", "name": name})
        # The robot splits this message on every ";" and keeps only the first two pieces.
        if ";" in meta or ";" in xml:
            raise LinkError("The configuration contains a character the robot cannot store.")
        self.link.send_and_confirm(commands.SAVE_CONFIGURATION, f"{meta};{xml}")
        self.refresh_configurations()
        self.restart_robot()

    def activate_configuration(self, meta: dict[str, Any]) -> None:
        self._require_idle()
        self.link.send_and_confirm(commands.ACTIVATE_CONFIGURATION, json.dumps(meta))
        self.restart_robot()

    def delete_configuration(self, meta: dict[str, Any]) -> None:
        self.link.send_and_confirm(commands.DELETE_CONFIGURATION, json.dumps(meta))
        self.refresh_configurations()

    def refresh_configurations(self) -> None:
        self.link.request(commands.REQUEST_CONFIGURATIONS, commands.REQUEST_CONFIGURATIONS_RESP)

    def scan_usb_devices(self) -> list[tuple[str, str]]:
        """Find USB devices on the robot, as (serial number, device type) pairs."""
        result = self.link.request(commands.SCAN, commands.SCAN_RESP, timeout=10).json()
        if error := result.get("errorMessage"):
            log.warning("Scan reported: %s", error)
        return [(entry["key"], entry["value"]) for entry in result.get("map", [])]

    def discover_modules(self, serial_number: str) -> list[dict[str, Any]]:
        """Find the hubs attached to one USB device."""
        return self.link.request(
            commands.DISCOVER_LYNX_MODULES,
            commands.DISCOVER_LYNX_MODULES_RESP,
            serial_number,
            timeout=10,
            accept=lambda reply: reply.json().get("serialNumber") == serial_number,
        ).json().get("modules", [])

    def _require_idle(self) -> None:
        with self.lock:
            if self.op_mode_active:
                raise LinkError("Stop the OpMode before changing the configuration.")


__all__ = ["AUTONOMOUS", "TELEOP", "Notice", "OpMode", "Station"]
