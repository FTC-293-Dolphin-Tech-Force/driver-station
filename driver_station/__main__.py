"""Command line entry point: python -m driver_station"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import webbrowser
from typing import NoReturn

from robocol import PeerDiscovery

from .gamepads import GamepadManager
from .keymap import KeyMaps, default_path
from .link import ROBOCOL_PORT
from .simulator import SIMULATOR_PORT, SimulatedRobot
from .station import Station
from .ui import create_app

log = logging.getLogger("driver_station")


def _address(text: str) -> tuple[str, int]:
    host, _, port = text.partition(":")
    try:
        return host, int(port or ROBOCOL_PORT)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not HOST or HOST:PORT") from None


def _version(text: str) -> tuple[int, int]:
    try:
        major, _, minor = text.partition(".")
        return int(major), int(minor or 0)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a version like 12.0") from None


def _parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="A FIRST Tech Challenge driver station for PC.")
    robot = parser.add_mutually_exclusive_group()
    robot.add_argument(
        "--robot",
        type=_address,
        action="append",
        metavar="IP[:PORT]",
        help="robot address; may be repeated (default: 192.168.43.1 and 192.168.49.1)",
    )
    robot.add_argument("--sim", action="store_true", help="connect to a built-in simulated robot")
    parser.add_argument("--port", type=int, default=8050, help="port for the browser window (default: 8050)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    parser.add_argument("--robocol-version", type=int, help="protocol version to announce, if the robot expects another")
    parser.add_argument("--sdk-version", type=_version, metavar="X.Y", help="FTC SDK version to announce")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every command")
    return parser.parse_args()


def _exit_in_use(port: int, error: OSError) -> NoReturn:
    sys.exit(f"Cannot use UDP port {port}: {error.strerror}. Is another driver station already running? Close it first.")


def main() -> None:
    args = _parse_arguments()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    # Dash polls several times a second. Its access log would bury everything else.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    discovery = PeerDiscovery()
    if args.robocol_version is not None:
        discovery.robocol_version = args.robocol_version
    if args.sdk_version:
        discovery.sdk_major_version, discovery.sdk_minor_version = args.sdk_version

    simulator = None
    robots = args.robot
    if args.sim:
        try:
            simulator = SimulatedRobot()
        except OSError as error:
            _exit_in_use(SIMULATOR_PORT, error)
        simulator.discovery.robocol_version = discovery.robocol_version
        simulator.start()
        robots = [simulator.address]

    station = Station(robots, discovery=discovery)
    try:
        station.link.start()
    except OSError as error:
        _exit_in_use(ROBOCOL_PORT, error)
    gamepads = GamepadManager(station, key_maps=KeyMaps(default_path()))
    gamepads.start()

    # Leave through the `finally` below when the process is asked to end, so that the robot stops.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    url = f"http://127.0.0.1:{args.port}"
    log.info("Driver station: %s (Ctrl+C to quit)", url)
    if not args.no_browser:
        opener = threading.Timer(1.0, webbrowser.open, [url])
        opener.daemon = True  # opens nothing if the program could not start
        opener.start()
    try:
        create_app(station, gamepads).run(host="127.0.0.1", port=args.port, debug=False, threaded=True)
    except KeyboardInterrupt:
        pass
    finally:
        station.link.close()
        if simulator:
            simulator.close()


if __name__ == "__main__":
    main()
