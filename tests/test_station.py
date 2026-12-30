"""The station against a simulated robot, over real UDP sockets."""

import json
import socket
import time

import pytest
from conftest import LOOPBACK, wait_for

from driver_station import commands, link, station as station_module
from driver_station.hardware_config import parse
from driver_station.link import LinkError
from driver_station.match_timer import Phase
from driver_station.station import Station
from robocol import Command, Gamepad, PeerDiscovery, PeerType, RobotState, Telemetry, deserialize


def run(station, name):
    station.select(name)
    station.init()
    wait_for(lambda: station.can_start)
    station.start()
    wait_for(lambda: station.running)


def sent(robot, name):
    return [command.extra for command in robot.commands if command.name == name]


# Connection


def test_connects_and_loads_the_robot(station):
    assert station.link.connected
    assert station.robot_state is RobotState.RUNNING
    assert [op_mode.name for op_mode in station.op_modes_of("AUTONOMOUS")] == ["Circle Auto", "Square Auto"]
    wait_for(lambda: station.active_configuration and station.battery and station.link.ping_ms is not None)
    assert station.active_configuration["name"] == "Competition"
    assert 12 < station.battery < 14


def test_disconnects_when_the_robot_goes_silent(station, robot, monkeypatch):
    monkeypatch.setattr(link, "DISCONNECT_TIMEOUT", 0.3)
    run(station, "Mecanum Drive")
    robot.close()
    wait_for(lambda: not station.link.connected)
    assert station.robot_state is RobotState.UNKNOWN
    assert not station.op_mode_active and not station.can_stop
    with pytest.raises(LinkError):
        station.link.send_command(commands.SCAN)


def test_ignores_packets_from_other_hosts(robot):
    # The only trusted host is 192.0.2.1, so replies from the simulator must not connect.
    station = Station([("192.0.2.1", 1)], LOOPBACK)
    station.link.start()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stranger:
        stranger.sendto(PeerDiscovery().serialize(), station.link._socket.getsockname())
        time.sleep(0.1)
    assert not station.link.connected
    station.link.close()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"peer_type": PeerType.NOT_CONNECTED_DUE_TO_PREEXISTING_CONNECTION}, "Another driver station"),
        ({"robocol_version": 125}, "robocol 125, not 124"),
    ],
)
def test_explains_why_a_robot_refuses(robot, change, reason):
    for name, value in change.items():
        setattr(robot.discovery, name, value)
    station = Station([robot.address], LOOPBACK)
    station.link.start()
    assert reason in wait_for(lambda: station.link.refusal)
    assert not station.link.connected
    station.link.close()


def test_malformed_packets_do_not_break_the_link(station, robot):
    robot.socket.sendto(b"\x05\x00", station.link._socket.getsockname())
    robot.send_command(commands.NOTIFY_OP_MODE_LIST, "not json")
    robot.send_command(commands.NOTIFY_OP_MODE_LIST, '[{"unexpected": 1}]')
    run(station, "Mecanum Drive")


# OpModes


def test_op_mode_life_cycle(station):
    assert not station.can_init
    station.select("Mecanum Drive")
    assert station.can_init and not station.can_start and not station.can_stop
    station.init()
    wait_for(lambda: station.can_start)
    assert not station.can_init and station.can_stop
    station.start()
    wait_for(lambda: station.running)
    assert not station.can_start and station.can_stop
    station.stop()
    wait_for(lambda: not station.op_mode_active)
    assert station.can_init


def test_double_clicking_init_does_not_start_the_robot(station, robot):
    station.select("Mecanum Drive")
    station.init()
    wait_for(lambda: station.can_start)
    station.init()
    time.sleep(0.1)
    assert sent(robot, commands.RUN_OP_MODE) == []


def test_stop_cancels_a_run_that_is_still_being_retried(station, robot):
    station.select("Mecanum Drive")
    station.init()
    wait_for(lambda: station.can_start)
    with station.lock:
        station.link.send_command(commands.RUN_OP_MODE, "Mecanum Drive")
        station.stop()
        pending = [p.command.extra for p in station.link._pending if p.command.name in link._OP_MODE_COMMANDS]
    assert pending == [commands.STOP_ROBOT]


def test_commands_are_retried_until_acknowledged_and_then_reported(monkeypatch):
    """A robot that never acknowledges: every retry must be identical, then the user is told."""
    monkeypatch.setattr(link, "COMMAND_RETRY_INTERVAL", 0.01)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as robot:
        robot.bind(LOOPBACK)
        robot.settimeout(2)
        station = Station([robot.getsockname()], LOOPBACK)
        station.link.start()
        _, address = robot.recvfrom(100)
        robot.sendto(PeerDiscovery().serialize(), address)
        wait_for(lambda: station.notice and "did not respond" in station.notice.text)
        station.link.close()
        robot.settimeout(0.05)
        packets = []
        try:
            while True:
                packets.append(robot.recv(65535))
        except TimeoutError:
            pass
    requests = [p for p in packets if (c := deserialize(p)) and isinstance(c, Command) and c.name == commands.REQUEST_OP_MODE_LIST]
    assert len(requests) == link.COMMAND_MAX_ATTEMPTS
    assert len(set(requests)) == 1


def test_repeated_commands_from_the_robot_are_handled_once(station, robot):
    run(station, "Mecanum Drive")
    calls = []
    station.on_command = lambda command: calls.append(command.name)
    duplicate = Command(1, 42, False, commands.SHOW_TOAST, '{"message": "hi", "duration": 1}')
    for _ in range(3):
        robot._send(duplicate)
    wait_for(lambda: calls)
    time.sleep(0.05)
    assert calls.count(commands.SHOW_TOAST) == 1


def test_crash_shows_the_error_and_stack_trace(station):
    run(station, "Crash Test")
    wait_for(lambda: not station.op_mode_active)
    assert "NullPointerException" in station.stack_trace
    wait_for(lambda: "uncaught exception" in station.system_message)
    assert station.system_message_is_error


def test_restart_robot(station, robot):
    station.restart_robot()
    wait_for(lambda: station.robot_state is RobotState.INIT)
    station.select("Mecanum Drive")
    assert not station.can_init
    wait_for(lambda: station.can_init)


# Safety


def test_closing_every_window_stops_the_robot(station, robot, monkeypatch):
    monkeypatch.setattr(station_module, "WINDOW_CLOSED_TIMEOUT", 0.2)
    station.window_opened()
    run(station, "Mecanum Drive")
    station.window_closed()
    time.sleep(0.4)
    assert station.running, "one window is still open"
    station.window_closed()
    wait_for(lambda: not station.op_mode_active)
    assert robot.active_op_mode == commands.STOP_ROBOT


def test_reloading_the_page_does_not_stop_the_robot(station, monkeypatch):
    monkeypatch.setattr(station_module, "WINDOW_CLOSED_TIMEOUT", 0.3)
    run(station, "Mecanum Drive")
    station.window_closed()
    time.sleep(0.1)
    station.window_opened()
    time.sleep(0.4)
    assert station.running


@pytest.mark.parametrize("leave", [lambda s: s.link.set_active(False), lambda s: s.link.close()])
def test_disconnecting_or_quitting_stops_the_robot(station, robot, leave):
    run(station, "Mecanum Drive")
    leave(station)
    wait_for(lambda: robot.active_op_mode == commands.STOP_ROBOT, timeout=1)


def test_held_sticks_are_repeated_and_released_sticks_go_quiet(station, robot, monkeypatch):
    monkeypatch.setattr(link, "GAMEPAD_REST_DURATION", 0.2)
    received = []
    monkeypatch.setattr(station.link, "_transmit", lambda data: received.append(deserialize(data)))

    def count():
        received.clear()
        time.sleep(0.25)
        return [p for p in received if isinstance(p, Gamepad)]

    assert count() == [], "an untouched gamepad sends nothing"
    station.link.set_gamepad(Gamepad(user=1, left_stick_y=-1))
    held = count()
    assert len(held) >= 4 and all(p.left_stick_y == -1 for p in held)
    station.link.set_gamepad(Gamepad(user=1))
    released = count()
    assert len(released) >= 3 and all(p.at_rest() for p in released)
    assert count() == []


# Match timer


def test_match_runs_from_autonomous_into_teleop(station, robot):
    station.timer.use_for_autonomous = station.timer.use_for_teleop = station.timer.run_teleop_after_autonomous = True
    station.select("Square Auto")
    assert station.queued == "Mecanum Drive", "the robot's autoTransition is preselected"
    station.init()
    wait_for(lambda: station.can_start)
    station.start()
    wait_for(lambda: station.timer.phase is Phase.AUTONOMOUS)

    station.timer._ends_at = time.monotonic()
    wait_for(lambda: station.timer.phase is Phase.TRANSITION and station.active_op_mode == "Mecanum Drive")
    assert not station.running
    station.timer._ends_at = time.monotonic()
    wait_for(lambda: station.running and station.timer.phase is Phase.TELEOP)
    station.timer._ends_at = time.monotonic()
    wait_for(lambda: not station.op_mode_active)


def test_stop_during_the_transition_keeps_teleop_from_starting(station, robot):
    station.timer.use_for_autonomous = station.timer.run_teleop_after_autonomous = True
    run(station, "Square Auto")
    station.timer._ends_at = time.monotonic()
    wait_for(lambda: station.timer.phase is Phase.TRANSITION)
    station.stop()
    assert station.timer.phase is None
    wait_for(lambda: not station.op_mode_active)
    time.sleep(0.05)
    assert sent(robot, commands.RUN_OP_MODE) == ["Square Auto"]


# Telemetry


def test_battery_packets_do_not_clear_the_telemetry(station):
    station.on_telemetry(Telemetry(tag="TELEMETRY_DATA", data_strings={"\0": "x : 1.5"}))
    station.on_telemetry(Telemetry(tag=commands.BATTERY_LEVEL_KEY, data_strings={commands.BATTERY_LEVEL_KEY: "12.5"}))
    assert station.telemetry == "x : 1.5" and station.battery == 12.5
    station.on_telemetry(
        Telemetry(tag=commands.BATTERY_LEVEL_KEY, data_strings={commands.BATTERY_LEVEL_KEY: "$no$voltage$sensor$"})
    )
    assert station.battery is None


# Configurations


def test_configuration_round_trip(station, robot):
    meta = station.configurations[0]
    xml = station.request_configuration(meta)
    assert parse(xml)[0].get("name") == "Control Hub Portal"

    station.save_configuration("Copy", xml)
    assert {entry["name"] for entry in station.configurations} == {"Competition", "Copy"}
    assert robot.configurations["Copy"] == xml
    wait_for(lambda: robot.state is RobotState.RUNNING and station.active_configuration["name"] == "Copy")

    station.activate_configuration(meta)
    wait_for(lambda: station.active_configuration["name"] == "Competition")
    station.delete_configuration({"name": "Copy"})
    assert [entry["name"] for entry in station.configurations] == ["Competition"]


def test_xml_the_robot_would_truncate_is_refused(station, robot):
    with pytest.raises(LinkError):
        station.save_configuration("Bad", '<Robot><Webcam name="a &amp; b" serialNumber="1"/></Robot>')
    assert "Bad" not in robot.configurations


def test_configuration_cannot_change_while_an_op_mode_is_active(station):
    run(station, "Mecanum Drive")
    with pytest.raises(LinkError, match="Stop the OpMode"):
        station.activate_configuration(station.configurations[0])


def test_scan(station):
    assert ("(embedded)", "LYNX_USB_DEVICE") in station.scan_usb_devices()
    assert [module["moduleAddress"] for module in station.discover_modules("(embedded)")] == [173, 2]


def test_toast(station, robot):
    robot.send_command(commands.SHOW_TOAST, json.dumps({"message": "Hello", "duration": 1}))
    wait_for(lambda: station.current_notice() and station.current_notice().text == "Hello")
