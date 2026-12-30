"""The Dash app: the frame around every page, plus the two endpoints assets/station.js uses."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator

from dash import Dash, Input, Output, State, ctx, dcc, html, no_update
from flask import Response, abort, request

from robocol import RobotState

from ..gamepads import GamepadManager
from ..link import LinkError
from ..station import Station
from . import configuration, control, field, graphing, keyboard

log = logging.getLogger(__name__)

STATUS_INTERVAL_MS = 200
ALIVE_INTERVAL = 0.5
FULL_BATTERY_VOLTS = 14.0
LOW_BATTERY_VOLTS = 11.5

TEAM = "293 Dolphin Tech Force"
FAVICON = '<link rel="icon" type="image/svg+xml" href="/assets/team-mark.svg">'

PAGES = {
    "/": ("Robot control", control.layout),
    "/configuration": ("Configuration", configuration.layout),
    "/keyboard": ("Keyboard", keyboard.layout),
    "/graphing": ("Graphing", graphing.layout),
    "/field": ("Field view", field.layout),
}

_STATE_NAMES = {
    RobotState.UNKNOWN: "Unknown",
    RobotState.NOT_STARTED: "Not started",
    RobotState.INIT: "Starting",
    RobotState.STOPPED: "Stopped",
    RobotState.EMERGENCY_STOP: "Emergency stop",
}


def create_app(station: Station, gamepads: GamepadManager) -> Dash:
    def report(error: Exception) -> None:
        # Without this, a click that fails would look like a click that was ignored.
        log.error("A callback failed", exc_info=error)
        station.notify(f"Something went wrong in the driver station: {error}", "error")

    app = Dash(
        "driver_station",
        title="293 Driver Station",
        update_title=None,
        suppress_callback_exceptions=True,  # pages add their components on demand
        on_error=report,
        enable_mcp=False,  # nothing but this window may drive the robot
    )
    app.index_string = app.index_string.replace("{%favicon%}", FAVICON)
    app.layout = _frame
    _register_endpoints(app, station, gamepads)
    _register_frame_callbacks(app, station, gamepads)
    for page in (control, configuration, graphing, field):
        page.register(app, station)
    keyboard.register(app, station, gamepads)
    return app


def _frame() -> html.Div:
    return html.Div(
        className="frame",
        children=[
            dcc.Location(id="url"),
            dcc.Interval(id="status-interval", interval=STATUS_INTERVAL_MS),
            html.Div("The driver station program has stopped. The robot is no longer under control.", className="server-lost"),
            html.Nav(
                className="nav",
                children=[
                    html.H1(html.Img(src="/assets/team-logo.svg", alt=f"{TEAM} driver station"), className="brand"),
                    *(dcc.Link(title, href=path, id=_nav_id(path), className="nav-link") for path, (title, _) in PAGES.items()),
                    html.P(
                        ["Sponsored by", html.Strong("Cape Henry Collegiate"), "Virginia Beach, VA"], className="sponsor"
                    ),
                ],
            ),
            html.Div(
                className="content",
                children=[
                    html.Header(
                        className="status-bar",
                        children=[
                            html.Div(id="robot-status", className="robot-status"),
                            html.Button("Stop", id="status-stop", className="stop small", hidden=True),
                            html.Div(id="battery", className="battery"),
                            html.Div(id="ping", className="ping"),
                            html.Div(className="pads", children=[*_pad_controls(1), *_pad_controls(2)]),
                            html.Button("Restart", id="restart-robot", className="quiet", title="Restart the robot controller app"),
                            html.Button(id="toggle-link", className="quiet"),
                        ],
                    ),
                    html.Div(id="notice", className="notice", hidden=True, role="status"),
                    html.Main(id="page"),
                ],
            ),
        ],
    )


def _nav_id(path: str) -> str:
    return "nav-" + (path.strip("/") or "control")


def _pad_controls(user: int) -> list:
    return [
        html.Span(f"Gamepad {user}", id=f"pad-{user}", className="pad"),
        # assets/station.js captures the keys in data-keys while this button is active.
        html.Button("Keyboard", id=f"keyboard-{user}", className="keyboard-toggle", **{"data-keys": ""}),
    ]


def _register_frame_callbacks(app: Dash, station: Station, gamepads: GamepadManager) -> None:
    @app.callback(
        Output("page", "children"),
        *(Output(_nav_id(path), "className") for path in PAGES),
        Input("url", "pathname"),
    )
    def show_page(pathname):
        path = pathname if pathname in PAGES else "/"
        classes = ["nav-link active" if path == candidate else "nav-link" for candidate in PAGES]
        return PAGES[path][1](station), *classes

    @app.callback(
        Output("robot-status", "children"),
        Output("robot-status", "className"),
        Output("status-stop", "hidden"),
        Output("battery", "children"),
        Output("ping", "children"),
        Output("restart-robot", "disabled"),
        Output("toggle-link", "children"),
        Output("notice", "children"),
        Output("notice", "className"),
        Output("notice", "hidden"),
        *(Output(f"pad-{user}", prop) for user in (1, 2) for prop in ("className", "title")),
        *(Output(f"keyboard-{user}", prop) for user in (1, 2) for prop in ("className", "data-keys")),
        Input("status-interval", "n_intervals"),
        State("url", "pathname"),
    )
    def refresh_status(_, pathname):
        with station.lock:
            text, kind = _describe_status(station)
            notice = station.current_notice()
            pads = []
            keyboards = []
            for user, slot in gamepads.slots.items():
                pads += _describe_pad(user, slot)
                keyboards += [
                    "keyboard-toggle active" if slot.keyboard else "keyboard-toggle",
                    " ".join(gamepads.key_maps.maps[user].values()),
                ]
            return (
                text,
                f"robot-status {kind}",
                pathname == "/" or not station.can_stop,
                _battery(station.battery),
                f"{station.link.ping_ms} ms" if station.link.ping_ms is not None else "",
                not station.link.connected or station.op_mode_active,
                "Disconnect" if station.link.active else "Connect",
                notice.text if notice else no_update,
                f"notice {notice.level}" if notice else no_update,
                notice is None,
                *pads,
                *keyboards,
            )

    @app.callback(Input("status-stop", "n_clicks"), prevent_initial_call=True)
    def stop(_):
        station.stop()

    @app.callback(Input("restart-robot", "n_clicks"), prevent_initial_call=True)
    def restart(_):
        try:
            station.restart_robot()
            station.notify("Restarting the robot")
        except LinkError as error:
            station.notify(str(error), "error")

    @app.callback(Input("toggle-link", "n_clicks"), prevent_initial_call=True)
    def toggle_link(_):
        station.link.set_active(not station.link.active)

    @app.callback(Input("keyboard-1", "n_clicks"), Input("keyboard-2", "n_clicks"), prevent_initial_call=True)
    def toggle_keyboard(*_):
        user = int(ctx.triggered_id.rsplit("-", 1)[1])
        gamepads.set_keyboard(user, not gamepads.slots[user].keyboard)


def _describe_status(station: Station) -> tuple[str, str]:
    """The status text and the CSS class that colours it."""
    if not station.link.active:
        return "Disconnected", "off"
    if not station.link.connected:
        refusal = station.link.refusal
        return (refusal, "error") if refusal else ("Looking for the robot…", "off")
    if station.robot_state != RobotState.RUNNING:
        kind = "error" if station.robot_state == RobotState.EMERGENCY_STOP else "waiting"
        return _STATE_NAMES[station.robot_state], kind
    if not station.op_mode_active:
        return "Ready", "ready"
    if station.running:
        return f"Running: {station.active_op_mode}", "running"
    return f"Initialized: {station.active_op_mode}", "waiting"


def _battery(volts: float | None) -> list | str:
    if volts is None:
        return ""
    level = max(0, min(100, volts / FULL_BATTERY_VOLTS * 100))
    low = volts < LOW_BATTERY_VOLTS
    bar = html.Span(className="battery-bar" + (" low" if low else ""), children=html.Span(style={"width": f"{level:.0f}%"}))
    return [bar, f"{volts:.2f} V", html.Span(" low", className="battery-low") if low else ""]


def _describe_pad(user: int, slot) -> tuple[str, str]:
    if slot.keyboard:
        return "pad active", f"Gamepad {user} is the keyboard"
    if slot.device is not None:
        return "pad active", f"Gamepad {user}: {slot.name}"
    combination = {1: "Start + A (Options + Cross)", 2: "Start + B (Options + Circle)"}[user]
    return "pad", f"Press {combination} on a controller to use it as gamepad {user}"


def _register_endpoints(app: Dash, station: Station, gamepads: GamepadManager) -> None:
    @app.server.before_request
    def only_this_computer() -> None:
        # Another website must not reach the robot by pointing its own domain at 127.0.0.1.
        if request.host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
            abort(403)

    @app.server.get("/station/alive")
    def alive() -> Response:
        """An endless stream that each window keeps open, so that closing the window is noticed."""

        def stream() -> Iterator[str]:
            station.window_opened()
            try:
                while True:
                    yield "data: \n\n"
                    time.sleep(ALIVE_INTERVAL)
            finally:
                station.window_closed()

        return Response(stream(), mimetype="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.server.post("/station/keys")
    def keys() -> tuple[str, int]:
        # Requiring JSON makes browsers ask permission before another website can post here.
        data = request.get_json()
        gamepads.set_keys(str(data["client"]), int(data["sequence"]), [str(key) for key in data["keys"]])
        return "", 204
