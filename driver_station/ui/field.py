"""Field view: the robot's position on the field, taken from telemetry."""

from __future__ import annotations

import math
import time

import plotly.graph_objects as go
from dash import Dash, Input, Output, Patch, State, dcc, html

from ..station import Station
from .value_picker import register_pickers, value_picker

REFRESH_INTERVAL_MS = 100
FIELD_SIZE = 3.6  # metres
ROBOT_SIZE = 0.4572  # 18 inches
TRAIL_SECONDS = 15
HALF = FIELD_SIZE / 2

LENGTH_UNITS = [
    {"label": "inches", "value": 0.0254},
    {"label": "millimeters", "value": 0.001},
    {"label": "centimeters", "value": 0.01},
    {"label": "meters", "value": 1},
]
ANGLE_UNITS = [{"label": "degrees", "value": math.pi / 180}, {"label": "radians", "value": 1}]
ORIGINS = {
    "center": (0, 0),
    "bottom left": (-HALF, -HALF),
    "bottom right": (HALF, -HALF),
    "top left": (-HALF, HALF),
    "top right": (HALF, HALF),
}
# The direction the robot faces when its heading is zero, as an angle from +X.
ZERO_HEADINGS = [
    {"label": "+X", "value": 0},
    {"label": "+Y", "value": math.pi / 2},
    {"label": "−X", "value": math.pi},
    {"label": "−Y", "value": -math.pi / 2},
]
# Captions to look for when the user has not chosen a telemetry value.
AUTOMATIC_KEYS = {
    "x": ("x", "robot x", "pose x", "x position"),
    "y": ("y", "robot y", "pose y", "y position"),
    "heading": ("heading", "h", "yaw", "robot heading", "pose heading"),
}


def layout(_: Station) -> html.Div:
    return html.Div(
        className="field-page",
        children=[
            dcc.Interval(id="field-interval", interval=REFRESH_INTERVAL_MS),
            html.Section(
                className="card field-settings",
                children=[
                    html.H2("Position"),
                    _setting("Origin", _choice("field-origin", list(ORIGINS), "center")),
                    _setting("0° faces", _choice("field-zero", ZERO_HEADINGS, math.pi / 2)),
                    _axis("X", "x", LENGTH_UNITS, [{"label": "right", "value": 1}, {"label": "left", "value": -1}]),
                    _axis("Y", "y", LENGTH_UNITS, [{"label": "up", "value": 1}, {"label": "down", "value": -1}]),
                    _axis(
                        "Heading",
                        "heading",
                        ANGLE_UNITS,
                        [{"label": "anticlockwise", "value": 1}, {"label": "clockwise", "value": -1}],
                    ),
                    html.Div(id="field-readout", className="readout"),
                ],
            ),
            html.Section(
                className="card",
                children=html.Div(
                    className="field",
                    children=dcc.Graph(id="field", figure=base_figure(), responsive=True, config={"staticPlot": True}),
                ),
            ),
        ],
    )


def _choice(component_id: str, options: list, value) -> dcc.Dropdown:
    return dcc.Dropdown(
        id=component_id,
        options=options,
        value=value,
        clearable=False,
        searchable=False,
        persistence=True,
        persistence_type="local",
    )


def _setting(label: str, *controls) -> html.Div:
    return html.Div([html.Label(label), *controls], className="setting")


def _axis(label: str, name: str, units: list, directions: list) -> html.Fieldset:
    return html.Fieldset(
        [
            html.Legend(label),
            _setting("Value", value_picker(f"field-{name}-key", "Automatic")),
            _setting("Unit", _choice(f"field-{name}-unit", units, units[0]["value"])),
            _setting("Increases", _choice(f"field-{name}-direction", directions, 1)),
        ]
    )


def base_figure() -> go.Figure:
    figure = go.Figure(
        go.Scatter(x=[], y=[], mode="lines", line={"color": "#ffffff", "width": 2}, opacity=0.6),
        layout={
            "margin": {"l": 0, "r": 0, "t": 0, "b": 0},
            "showlegend": False,
            "images": [
                {
                    "source": "/assets/field.png",
                    "xref": "x",
                    "yref": "y",
                    "x": -HALF,
                    "y": HALF,
                    "sizex": FIELD_SIZE,
                    "sizey": FIELD_SIZE,
                    "sizing": "stretch",
                    "layer": "below",
                }
            ],
        },
    )
    figure.update_xaxes(range=[-HALF, HALF], visible=False, constrain="domain")
    figure.update_yaxes(range=[-HALF, HALF], visible=False, constrain="domain", scaleanchor="x")
    return figure


def find_key(axis: str, chosen: str | None, available: list[str]) -> str | None:
    """The chosen telemetry value, or else the first one with a familiar name."""
    if chosen:
        return chosen
    by_name = {key.casefold(): key for key in reversed(available)}
    return next((by_name[name] for name in AUTOMATIC_KEYS[axis] if name in by_name), None)


def robot_shapes(x: float, y: float, heading: float) -> list[dict]:
    """The robot's outline and the line to its front, for a heading measured from +X."""

    def corner(forward: float, left: float) -> str:
        px = x + forward * math.cos(heading) - left * math.sin(heading)
        py = y + forward * math.sin(heading) + left * math.cos(heading)
        return f"{px:.4f},{py:.4f}"

    r = ROBOT_SIZE / 2
    outline = f"M{corner(r, r)} L{corner(r, -r)} L{corner(-r, -r)} L{corner(-r, r)} Z"
    front = f"M{corner(0, 0)} L{corner(r, 0)}"
    # White with team colours: all red or all blue would look like one of the alliances.
    return [
        {"type": "path", "path": outline, "fillcolor": "rgba(255, 255, 255, 0.9)", "line": {"color": "#446581", "width": 4}},
        {"type": "path", "path": front, "line": {"color": "#d7124d", "width": 5}},
    ]


def register(app: Dash, station: Station) -> None:
    axes = ("x", "y", "heading")

    register_pickers(app, station, "field-interval", *(f"field-{axis}-key" for axis in axes))

    @app.callback(
        Output("field", "figure"),
        Output("field-readout", "children"),
        Input("field-interval", "n_intervals"),
        State("field-origin", "value"),
        State("field-zero", "value"),
        *(State(f"field-{axis}-{setting}", "value") for axis in axes for setting in ("key", "unit", "direction")),
    )
    def refresh_field(_, origin, zero_heading, *settings):
        origin_x, origin_y = ORIGINS[origin]
        with station.lock:
            available = station.history.keys
            keys, scales = {}, {}
            for index, axis in enumerate(axes):
                chosen, unit, direction = settings[index * 3 : index * 3 + 3]
                keys[axis] = find_key(axis, chosen, available)
                scales[axis] = unit * direction
            latest = {axis: station.history.latest(key) if key else None for axis, key in keys.items()}
            since = time.time() - TRAIL_SECONDS
            x_points = station.history.points(keys["x"], since) if keys["x"] else []
            y_points = dict(station.history.points(keys["y"], since)) if keys["y"] else {}

        figure = Patch()
        if latest["x"] is None or latest["y"] is None:
            figure["layout"]["shapes"] = []
            figure["data"][0]["x"] = figure["data"][0]["y"] = []
            return figure, "No position in the telemetry yet. Add x, y and heading values, or choose them above."

        x = origin_x + latest["x"] * scales["x"]
        y = origin_y + latest["y"] * scales["y"]
        heading = zero_heading + (latest["heading"] or 0) * scales["heading"]
        trail = [
            (origin_x + value * scales["x"], origin_y + y_points[t] * scales["y"]) for t, value in x_points if t in y_points
        ]
        figure["layout"]["shapes"] = robot_shapes(x, y, heading)
        figure["data"][0]["x"] = [point[0] for point in trail]
        figure["data"][0]["y"] = [point[1] for point in trail]
        readout = [html.Div(f"{keys[axis]}: {latest[axis]:.2f}") for axis in axes if latest[axis] is not None]
        return figure, readout
