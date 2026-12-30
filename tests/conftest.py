import time

import pytest

from driver_station.simulator import SimulatedRobot
from driver_station.station import Station

LOOPBACK = ("127.0.0.1", 0)


def wait_for(condition, timeout=3.0):
    """Poll until the condition holds. The link and the simulator run on their own threads."""
    deadline = time.monotonic() + timeout
    while not (result := condition()):
        assert time.monotonic() < deadline, "timed out waiting for a condition"
        time.sleep(0.005)
    return result


@pytest.fixture
def robot():
    robot = SimulatedRobot(LOOPBACK)
    robot.start()
    yield robot
    robot.close()


@pytest.fixture
def station(robot):
    """A station with one open window, connected and fully loaded."""
    station = Station([robot.address], LOOPBACK)
    station.window_opened()
    station.link.start()
    wait_for(lambda: station.op_modes and station.device_types and station.can_init is False)
    wait_for(lambda: station.robot_state.name == "RUNNING")
    yield station
    station.link.close()
