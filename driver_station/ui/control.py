"""Robot control: choose an OpMode, run it, and watch its telemetry."""

from __future__ import annotations

import time

from dash import Dash, Input, Output, State, dcc, html, no_update

from ..link import LinkError
from ..match_timer import AUTONOMOUS, TELEOP, format_time
from ..station import Station
from .graphing import graph_panel

REFRESH_INTERVAL_MS = 100
_DEFAULT_GROUP = "$$$$$$$"
_TIMER_OPTIONS = {
    "use_for_autonomous": "Use the timer for autonomous",
    "use_for_teleop": "Use the timer for TeleOp",
    "run_teleop_after_autonomous": "Initialize and run TeleOp after autonomous",
}


def layout(station: Station) -> html.Div:
    return html.Div(
        className="control-page",
        children=[
            dcc.Interval(id="control-interval", interval=REFRESH_INTERVAL_MS),
            html.Div(
                className="control-column",
                children=[
                    html.Section(
                        className="card",
                        children=[
                            html.H2("OpMode"),
                            html.Div(
                                className="pickers",
                                children=[
                                    dcc.Dropdown(id="pick-autonomous", placeholder="Autonomous", options=[]),
                                    dcc.Dropdown(id="pick-teleop", placeholder="TeleOp", options=[]),
                                ],
                            ),
                            html.Div(id="selected-op-mode", className="selected-op-mode"),
                            html.Div(
                                className="run-buttons",
                                children=[
                                    html.Button("Init", id="init", className="init", disabled=True),
                                    html.Button("Start", id="start", className="start", disabled=True),
                                    html.Button("Stop", id="stop", className="stop", disabled=True),
                                ],
                            ),
                            html.Div(
                                id="queue-row",
                                className="queue-row",
                                hidden=True,
                                children=[
                                    html.Label(id="queued-op-mode"),
                                    dcc.Dropdown(id="pick-queued", placeholder="Choose the next TeleOp", options=[]),
                                ],
                            ),
                        ],
                    ),
                    html.Section(
                        className="card timer-card",
                        children=[
                            html.H2("Match timer"),
                            html.Div("0:00", id="timer", className="timer"),
                            dcc.Checklist(
                                id="timer-options",
                                options=[{"label": label, "value": name} for name, label in _TIMER_OPTIONS.items()],
                                value=[name for name in _TIMER_OPTIONS if getattr(station.timer, name)],
                            ),
                        ],
                    ),
                ],
            ),
            html.Div(
                className="control-main",
                children=[
                    html.Section(
                        className="card telemetry-card",
                        children=[
                            html.Div(
                                className="card-header",
                                children=[
                                    html.H2("Telemetry"),
                                    dcc.Checklist(
                                        id="show-graph",
                                        options=[{"label": "Show graph", "value": "graph"}],
                                        value=[],
                                        persistence=True,
                                        persistence_type="local",
                                    ),
                                    html.A("Graphing ↗", href="/graphing", target="_blank"),
                                    html.A("Field view ↗", href="/field", target="_blank"),
                                ],
                            ),
                            html.Div(id="system-message", hidden=True, role="alert"),
                            html.Div(
                                id="stack-trace",
                                className="stack-trace",
                                hidden=True,
                                children=[
                                    html.Div(
                                        className="card-header",
                                        children=[
                                            html.H3("Uncaught exception"),
                                            html.Button("Dismiss", id="dismiss-stack-trace", className="quiet"),
                                        ],
                                    ),
                                    html.Pre(id="stack-trace-text"),
                                ],
                            ),
                            html.Pre(id="telemetry", className="telemetry"),
                        ],
                    ),
                    html.Div(id="control-graph", className="control-graph"),
                ],
            ),
        ],
    )


def _options(station: Station, flavor: str) -> list[dict[str, str]]:
    options = []
    for op_mode in station.op_modes_of(flavor):
        group = f" ({op_mode.group})" if op_mode.group and op_mode.group != _DEFAULT_GROUP else ""
        options.append({"label": op_mode.name + group, "value": op_mode.name})
    return options


def register(app: Dash, station: Station) -> None:
    @app.callback(
        Output("pick-autonomous", "options"),
        Output("pick-teleop", "options"),
        Output("pick-queued", "options"),
        Output("selected-op-mode", "children"),
        Output("init", "disabled"),
        Output("start", "disabled"),
        Output("stop", "disabled"),
        Output("queue-row", "hidden"),
        Output("queued-op-mode", "children"),
        Output("timer", "children"),
        Output("system-message", "children"),
        Output("system-message", "className"),
        Output("system-message", "hidden"),
        Output("stack-trace-text", "children"),
        Output("stack-trace", "hidden"),
        Output("telemetry", "children"),
        Input("control-interval", "n_intervals"),
        State("pick-autonomous", "options"),
        State("pick-teleop", "options"),
    )
    def refresh(_, shown_autonomous, shown_teleop):
        with station.lock:
            autonomous = _options(station, AUTONOMOUS)
            teleop = _options(station, TELEOP)
            # Replacing the options would close a menu the user has open.
            if autonomous == shown_autonomous:
                autonomous = no_update
            if teleop == shown_teleop:
                teleop = no_update
            selected = station.find_op_mode(station.selected)
            seconds = station.timer.seconds(time.monotonic(), selected.flavor if selected else None, bool(station.queued))
            return (
                autonomous,
                teleop,
                teleop,
                station.selected or html.Span("No OpMode selected", className="muted"),
                not station.can_init,
                not station.can_start,
                not station.can_stop,
                not station.can_queue,
                f"Up next: {station.queued}" if station.queued else "Nothing queued after autonomous",
                format_time(seconds),
                station.system_message,
                "system-message " + ("error" if station.system_message_is_error else "warning"),
                not station.system_message,
                station.stack_trace,
                not station.stack_trace,
                station.telemetry,
            )

    @app.callback(Output("control-graph", "children"), Input("show-graph", "value"))
    def show_graph(shown):
        return graph_panel() if shown else None

    # The menus only pick. The choice is shown beneath them, the same in every open window.
    @app.callback(
        Output("pick-autonomous", "value"), Input("pick-autonomous", "value"), prevent_initial_call=True
    )
    @app.callback(Output("pick-teleop", "value"), Input("pick-teleop", "value"), prevent_initial_call=True)
    def pick(name):
        if name:
            station.select(name)
        return None

    @app.callback(Output("pick-queued", "value"), Input("pick-queued", "value"), prevent_initial_call=True)
    def pick_queued(name):
        if name:
            station.queue(name)
        return None

    @app.callback(Input("timer-options", "value"), prevent_initial_call=True)
    def set_timer_options(enabled):
        with station.lock:
            for name in _TIMER_OPTIONS:
                setattr(station.timer, name, name in enabled)

    for button, action in (("init", station.init), ("start", station.start), ("stop", station.stop)):
        app.callback(Input(button, "n_clicks"), prevent_initial_call=True)(_click_handler(station, action))

    @app.callback(Input("dismiss-stack-trace", "n_clicks"), prevent_initial_call=True)
    def dismiss_stack_trace(_):
        with station.lock:
            station.stack_trace = ""


def _click_handler(station: Station, action):
    def click(_):
        try:
            action()
        except LinkError as error:
            station.notify(str(error), "error")

    return click
