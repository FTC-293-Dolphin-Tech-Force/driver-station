"""A pretend Robot Controller, for trying the driver station without a robot and for the tests.

It speaks robocol over UDP like the real one: it answers discovery and heartbeats, acknowledges
commands, runs a few OpModes, stops when it loses the station, and stores configurations.
"""

from __future__ import annotations

import json
import logging
import math
import select
import socket
import threading
import time
from collections import deque
from typing import Any

from robocol import (
    Command,
    Gamepad,
    Heartbeat,
    Packet,
    PeerDiscovery,
    PeerType,
    RobotState,
    Telemetry,
    deserialize,
)
from robocol.gamepad import AXES, BUTTONS

from . import commands

log = logging.getLogger(__name__)

SIMULATOR_PORT = 20885
TELEMETRY_INTERVAL = 0.05
BATTERY_INTERVAL = 1.0
RESTART_DURATION = 1.0
METERS_PER_INCH = 0.0254

OP_MODES = [
    {"flavor": "TELEOP", "group": "Drive", "name": "Mecanum Drive"},
    {"flavor": "TELEOP", "group": "Test", "name": "Rumble Test"},
    {"flavor": "TELEOP", "group": "Test", "name": "Crash Test"},
    {"flavor": "AUTONOMOUS", "group": "Drive", "name": "Square Auto", "autoTransition": "Mecanum Drive"},
    {"flavor": "AUTONOMOUS", "group": "Drive", "name": "Circle Auto"},
    {"flavor": "SYSTEM", "group": "$$$$$$$", "name": commands.STOP_ROBOT},
]

DEVICE_TYPES = [
    {"flavor": "BUILT_IN", "name": "Expansion Hub", "xmlTag": "LynxModule"},
    {"flavor": "MOTOR", "name": "goBILDA 5202/3/4 series", "xmlTag": "goBILDA5202SeriesMotor"},
    {"flavor": "MOTOR", "name": "REV Robotics Core Hex Motor", "xmlTag": "RevRoboticsCoreHexMotor"},
    {"flavor": "MOTOR", "name": "REV Robotics Ultraplanetary HD Hex Motor", "xmlTag": "RevRoboticsUltraplanetaryHDHexMotor"},
    {"flavor": "SERVO", "name": "Servo", "xmlTag": "Servo"},
    {"flavor": "SERVO", "name": "Continuous Rotation Servo", "xmlTag": "ContinuousRotationServo"},
    {"flavor": "DIGITAL_IO", "name": "Digital Device", "xmlTag": "DigitalDevice"},
    {"flavor": "DIGITAL_IO", "name": "REV Touch Sensor", "xmlTag": "RevTouchSensor"},
    {"flavor": "ANALOG_SENSOR", "name": "Analog Input", "xmlTag": "AnalogInput"},
    {"flavor": "I2C", "name": "BHI260 IMU in Control Hub", "xmlTag": "ControlHubImuBHI260AP"},
    {"flavor": "I2C", "name": "goBILDA Pinpoint Odometry Computer", "xmlTag": "goBILDAPinpoint"},
    {"flavor": "I2C", "name": "REV Color/Range Sensor", "xmlTag": "RevColorSensorV3"},
]

COMPETITION_CONFIG = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Robot type="FirstInspires-FTC">
  <LynxUsbDevice name="Control Hub Portal" serialNumber="(embedded)" parentModuleAddress="173">
    <LynxModule name="Control Hub" port="173">
      <goBILDA5202SeriesMotor name="leftFront" port="0" />
      <goBILDA5202SeriesMotor name="rightFront" port="1" />
      <goBILDA5202SeriesMotor name="leftBack" port="2" />
      <goBILDA5202SeriesMotor name="rightBack" port="3" />
      <Servo name="claw" port="0" />
      <ControlHubImuBHI260AP name="imu" port="0" bus="0" />
      <goBILDAPinpoint name="odometry" port="0" bus="1" />
    </LynxModule>
  </LynxUsbDevice>
</Robot>
"""

CRASH_TRACE = """java.lang.NullPointerException: Attempt to invoke interface method 'void com.qualcomm.robotcore.hardware.DcMotor.setPower(double)' on a null object reference
\tat org.firstinspires.ftc.teamcode.CrashTest.loop(CrashTest.java:42)
\tat com.qualcomm.robotcore.eventloop.opmode.OpMode.internalRunOpMode(OpMode.java:181)
\tat com.qualcomm.robotcore.eventloop.opmode.OpModeInternal.lambda$internalInit$0(OpModeInternal.java:188)"""


class SimulatedRobot:
    def __init__(self, bind: tuple[str, int] = ("127.0.0.1", SIMULATOR_PORT)) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(bind)
        self.address: tuple[str, int] = self.socket.getsockname()

        self.discovery = PeerDiscovery()
        self.state = RobotState.RUNNING
        self.active_op_mode = commands.STOP_ROBOT
        self.running = False
        self.gamepads = {1: Gamepad(user=1), 2: Gamepad(user=2)}
        self.configurations = {"Competition": COMPETITION_CONFIG}
        self.active_configuration = "Competition"
        self.commands: list[Command] = []  # everything received, for the tests

        self.x = self.y = self.heading = 0.0
        self._velocity = (0.0, 0.0, 0.0)
        self._battery = 13.2

        self._peer: tuple[str, int] | None = None
        self._last_received = 0.0
        self._seq_num = 0
        self._last_timestamp = 0
        self._pending: dict[tuple[str, int], tuple[bytes, float]] = {}
        self._recent: deque[tuple[str, int]] = deque(maxlen=16)
        self._last_step = time.monotonic()
        self._last_telemetry = self._last_battery = 0.0
        self._started_at = 0.0
        self._restart_at: float | None = None
        self._crash_at: float | None = None
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="simulated-robot", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stopping.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)
        self.socket.close()

    # Network

    def _run(self) -> None:
        while not self._stopping.is_set():
            if select.select([self.socket], [], [], 0.005)[0]:
                try:
                    data, sender = self.socket.recvfrom(65535)
                except ConnectionResetError:  # Windows: the station's port is closed
                    continue
                if packet := deserialize(data):
                    self._receive(packet, sender)
            self._step(time.monotonic())

    def _receive(self, packet: Packet, sender: tuple[str, int]) -> None:
        if isinstance(packet, PeerDiscovery):
            self._answer_discovery(packet, sender)
        if sender != self._peer:
            return
        self._last_received = time.monotonic()
        if isinstance(packet, Heartbeat):
            now = time.time_ns() // 1_000_000
            packet.robot_state, packet.t1, packet.t2 = self.state, now, now
            self._send(packet)
        elif isinstance(packet, Gamepad) and packet.user in self.gamepads:
            self.gamepads[packet.user] = packet
        elif isinstance(packet, Command):
            identity = (packet.name, packet.timestamp)
            if packet.acknowledged:
                self._pending.pop(identity, None)
                return
            self._send(packet.acknowledgement())
            if identity not in self._recent:
                self._recent.append(identity)
                self.commands.append(packet)
                self._execute(packet)

    def _answer_discovery(self, packet: PeerDiscovery, sender: tuple[str, int]) -> None:
        reply = PeerDiscovery(**vars(self.discovery))
        if self._peer and sender != self._peer:
            reply.peer_type = PeerType.NOT_CONNECTED_DUE_TO_PREEXISTING_CONNECTION
        elif packet.robocol_version == self.discovery.robocol_version:
            if not self._peer:
                log.info("Station %s connected", sender)
            self._peer = sender
            self._last_received = time.monotonic()
        self.socket.sendto(reply.serialize(), sender)

    def _send(self, packet: Packet) -> None:
        if self._peer:
            self.socket.sendto(packet.serialize(), self._peer)

    def send_command(self, name: str, extra: str = "") -> None:
        self._seq_num += 1
        self._last_timestamp = max(self._last_timestamp + 1, time.monotonic_ns())
        command = Command(self._seq_num, self._last_timestamp, False, name, extra)
        self._pending[name, command.timestamp] = (command.serialize(), time.monotonic())
        self._send(command)

    def send_telemetry(self, tag: str, strings: dict[str, str]) -> None:
        now = time.time_ns() // 1_000_000
        self._send(Telemetry(timestamp=now, robot_state=self.state, tag=tag, data_strings=strings))

    # Commands

    def _execute(self, command: Command) -> None:
        match command.name:
            case commands.INIT_OP_MODE:
                # The previous OpMode's error goes away when another one starts.
                self.send_telemetry(commands.SYSTEM_NONE_KEY, {commands.SYSTEM_NONE_KEY: ""})
                self._init_op_mode(command.extra)
            case commands.RUN_OP_MODE:
                if command.extra != self.active_op_mode:
                    self._init_op_mode(command.extra)
                self.running = True
                self._started_at = time.monotonic()
                self._crash_at = self._started_at + 0.5 if command.extra == "Crash Test" else None
                self.send_command(commands.NOTIFY_RUN_OP_MODE, command.extra)
            case commands.RESTART_ROBOT:
                self._stop()
                self.state = RobotState.INIT
                self._restart_at = time.monotonic() + RESTART_DURATION
            case commands.REQUEST_OP_MODE_LIST:
                self.send_command(commands.NOTIFY_OP_MODE_LIST, json.dumps(OP_MODES))
            case commands.REQUEST_USER_DEVICE_TYPES:
                self.send_command(commands.NOTIFY_USER_DEVICE_LIST, json.dumps(DEVICE_TYPES))
            case commands.REQUEST_CONFIGURATIONS:
                files = [_config_meta(name) for name in self.configurations]
                self.send_command(commands.REQUEST_CONFIGURATIONS_RESP, json.dumps(files))
            case commands.REQUEST_ACTIVE_CONFIG:
                self._notify_active_configuration()
            case commands.REQUEST_PARTICULAR_CONFIGURATION:
                if xml := self.configurations.get(command.json()["name"]):
                    self.send_command(commands.REQUEST_PARTICULAR_CONFIGURATION_RESP, xml)
            case commands.SAVE_CONFIGURATION:
                meta, xml = command.extra.split(";")[:2]  # the real robot truncates here too
                self.active_configuration = json.loads(meta)["name"]
                self.configurations[self.active_configuration] = xml
                self._notify_active_configuration()
            case commands.ACTIVATE_CONFIGURATION:
                self.active_configuration = command.json()["name"]
                self._notify_active_configuration()
            case commands.DELETE_CONFIGURATION:
                self.configurations.pop(command.json()["name"], None)
            case commands.SCAN:
                devices = [("(embedded)", "LYNX_USB_DEVICE"), ("CAM12345", "WEBCAM")]
                found = {"errorMessage": "", "map": [{"key": key, "value": value} for key, value in devices]}
                self.send_command(commands.SCAN_RESP, json.dumps(found))
            case commands.DISCOVER_LYNX_MODULES:
                modules = [
                    {"imuType": "BHI260", "moduleAddress": 173, "revProductNumber": 0x311152, "isParent": True},
                    {"imuType": "none", "moduleAddress": 2, "revProductNumber": 0x311152, "isParent": False},
                ]
                reply = {"serialNumber": command.extra, "modules": modules}
                self.send_command(commands.DISCOVER_LYNX_MODULES_RESP, json.dumps(reply))

    def _notify_active_configuration(self) -> None:
        self.send_command(commands.NOTIFY_ACTIVE_CONFIGURATION, json.dumps(_config_meta(self.active_configuration)))

    def _init_op_mode(self, name: str) -> None:
        self.active_op_mode = name
        self.running = False
        self._crash_at = None
        self._velocity = (0.0, 0.0, 0.0)
        if name != commands.STOP_ROBOT:
            self.x = self.y = self.heading = 0.0
        self.send_command(commands.NOTIFY_INIT_OP_MODE, name)

    def _stop(self) -> None:
        if self.active_op_mode != commands.STOP_ROBOT:
            self._init_op_mode(commands.STOP_ROBOT)

    # Simulation

    def _step(self, now: float) -> None:
        elapsed, self._last_step = now - self._last_step, now
        if self._peer and now - self._last_received > 2.0:
            log.info("Lost the station, stopping")
            self._stop()
            self._peer = None
            self._pending.clear()
        for identity, (data, sent) in list(self._pending.items()):
            if self._peer and now - sent > 0.2:
                self._pending[identity] = (data, now)
                self.socket.sendto(data, self._peer)

        if self._restart_at and now >= self._restart_at:
            self._restart_at = None
            self.state = RobotState.RUNNING
            self.send_command(commands.NOTIFY_ROBOT_STATE, str(int(self.state)))
        if self._crash_at and now >= self._crash_at:
            self.send_command(commands.SHOW_STACKTRACE, CRASH_TRACE)
            self.send_telemetry(
                commands.SYSTEM_ERROR_KEY,
                {commands.SYSTEM_ERROR_KEY: "User code threw an uncaught exception: NullPointerException"},
            )
            self._stop()

        if self.running:
            self._drive(elapsed, now - self._started_at)
        load = sum(abs(v) for v in self._velocity)
        self._battery += (13.2 - 0.5 * load - self._battery) * min(1.0, elapsed * 2)

        if now - self._last_battery > BATTERY_INTERVAL:
            self._last_battery = now
            self.send_telemetry(commands.BATTERY_LEVEL_KEY, {commands.BATTERY_LEVEL_KEY: f"{self._battery:.2f}"})
        if self.active_op_mode != commands.STOP_ROBOT and now - self._last_telemetry > TELEMETRY_INTERVAL:
            self._last_telemetry = now
            self._send_op_mode_telemetry(now)

    def _drive(self, elapsed: float, running_for: float) -> None:
        pad = self.gamepads[1]
        forward = strafe = turn = 0.0
        if self.active_op_mode == "Mecanum Drive":
            forward, strafe, turn = -pad.left_stick_y, pad.left_stick_x, pad.right_stick_x
        elif self.active_op_mode == "Square Auto":
            leg = int(running_for / 2) % 4
            forward, strafe = [(0.4, 0), (0, 0.4), (-0.4, 0), (0, -0.4)][leg]
        elif self.active_op_mode == "Circle Auto":
            forward, turn = 0.5, -0.5
        elif self.active_op_mode == "Rumble Test" and pad.a:
            effect = {"user": 1, "steps": [{"large": 255, "small": 255, "duration": 200}]}
            self.gamepads[1] = Gamepad(user=1)
            self.send_command(commands.RUMBLE_EFFECT, json.dumps(effect))

        # Ease towards the requested speed, like a robot with some mass.
        ease = min(1.0, elapsed * 6)
        target = (forward * 1.5, strafe * 1.2, -turn * math.pi)
        self._velocity = tuple(v + (t - v) * ease for v, t in zip(self._velocity, target))
        ahead, right, spin = self._velocity
        # Heading 0 faces +Y and grows anticlockwise.
        self.x += (-math.sin(self.heading) * ahead + math.cos(self.heading) * right) * elapsed
        self.y += (math.cos(self.heading) * ahead + math.sin(self.heading) * right) * elapsed
        self.heading += spin * elapsed
        limit = 1.8 - 0.2286
        self.x, self.y = max(-limit, min(limit, self.x)), max(-limit, min(limit, self.y))

    def _send_op_mode_telemetry(self, now: float) -> None:
        ahead, right, _ = self._velocity
        lines = [
            f"Status : {'Running' if self.running else 'Initialized'}",
            f"Run time : {now - self._started_at if self.running else 0:.2f}",
            f"x : {self.x / METERS_PER_INCH:.2f}",
            f"y : {self.y / METERS_PER_INCH:.2f}",
            f"heading : {math.degrees(self.heading):.1f}",
            f"speed : {math.hypot(ahead, right) / METERS_PER_INCH:.2f}",
            f"battery : {self._battery:.2f}",
            *(f"gamepad {user} : {_describe_gamepad(pad)}" for user, pad in self.gamepads.items()),
        ]
        self.send_telemetry("TELEMETRY_DATA", {f"\0{index}": line for index, line in enumerate(lines)})


def _describe_gamepad(pad: Gamepad) -> str:
    """Everything that is pressed or pushed, for trying out controllers and key maps."""
    pushed = [f"{axis} {value:.2f}" for axis in AXES if (value := getattr(pad, axis))]
    return ", ".join(pushed + [button for button in BUTTONS if getattr(pad, button)]) or "at rest"


def _config_meta(name: str) -> dict[str, Any]:
    return {"isDirty": False, "location": "LOCAL_STORAGE", "name": name, "resourceId": 0}
