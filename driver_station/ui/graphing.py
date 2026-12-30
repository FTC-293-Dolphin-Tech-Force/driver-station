"""Graphing: numeric telemetry over time, on its own page and optionally on the Robot control page."""

from __future__ import annotations

import csv
import io
import time

import plotly.graph_objects as go
from dash import Dash, Input, Output, State, ctx, dcc, html
from dash.exceptions import PreventUpdate
from plotly.subplots import make_subplots

from ..station import Station
from .value_picker import register_pickers, value_picker

REFRESH_INTERVAL_MS = 250
MAX_POINTS = 1000

# Categorical colours, led by a brighter team blue and the team red. Their order keeps neighbours distinguishable
# with colour blindness, so check that again before changing any of them.
SERIES_COLORS = ["#2f78b7", "#d7124d", "#00a383", "#f2a600", "#6a4ce2", "#008a17", "#ee7fac", "#c2560e"]
INK, MUTED, GRID, AXIS = "#1b242b", "#5b6871", "#e4e9ec", "#bcc7cf"
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


class SeriesColors:
    """Gives each telemetry key a colour that stays the same while other keys come and go."""

    def __init__(self) -> None:
        self._slots: dict[str, int] = {}

    def assign(self, keys: list[str]) -> dict[str, str]:
        for key in keys:
            if key in self._slots:
                continue
            taken = set(self._slots.values())
            shown = {self._slots[other] for other in keys if other in self._slots}
            slots = range(len(SERIES_COLORS))
            # Prefer an unused colour, then one that belongs to a key that is not shown.
            slot = next((s for s in slots if s not in taken), None)
            if slot is None:
                slot = next(s for s in slots if s not in shown)
                self._slots = {k: s for k, s in self._slots.items() if s != slot}
            self._slots[key] = slot
        return {key: SERIES_COLORS[self._slots[key]] for key in keys}


def layout(_: Station) -> html.Section:
    return graph_panel()


def graph_panel() -> html.Section:
    """The graph and its controls. A window can show only one, which keeps its settings wherever it is shown."""
    return html.Section(
        className="card graph-card",
        children=[
            dcc.Interval(id="graph-interval", interval=REFRESH_INTERVAL_MS),
            dcc.Store(id="paused-at"),
            dcc.Download(id="download-csv"),
            html.Div(
                className="toolbar",
                children=[
                    value_picker("graph-keys", "Choose telemetry values", multi=True, className="full-row"),
                    dcc.Dropdown(
                        id="graph-window",
                        options=[
                            {"label": "Last 10 s", "value": 10},
                            {"label": "Last 30 s", "value": 30},
                            {"label": "Last 1 min", "value": 60},
                            {"label": "Last 5 min", "value": 300},
                        ],
                        value=30,
                        clearable=False,
                        searchable=False,
                        persistence=True,
                        persistence_type="local",
                    ),
                    dcc.RadioItems(
                        id="graph-axes",
                        options=[
                            {"label": "Shared axis", "value": "shared"},
                            {"label": "Separate", "value": "separate"},
                        ],
                        value="shared",
                        inline=True,
                        persistence=True,
                        persistence_type="local",
                    ),
                    html.Button("Pause", id="pause-graph"),
                    html.Button("Export CSV", id="export-csv", className="quiet"),
                    html.Button("Clear", id="clear-graph", className="quiet"),
                ],
            ),
            html.Div(dcc.Graph(id="graph", responsive=True, config={"displaylogo": False}), className="graph"),
            html.Div(id="graph-table"),
        ],
    )


def register(app: Dash, station: Station) -> None:
    colors = SeriesColors()

    register_pickers(app, station, "graph-interval", "graph-keys")

    @app.callback(
        Output("graph", "figure"),
        Output("graph-table", "children"),
        Input("graph-interval", "n_intervals"),
        Input("graph-keys", "value"),
        Input("graph-window", "value"),
        Input("graph-axes", "value"),
        Input("paused-at", "data"),
    )
    def refresh_graph(_, keys, window, axes, paused_at):
        if paused_at and ctx.triggered_id == "graph-interval":
            raise PreventUpdate
        keys = keys or []
        shown = keys[: len(SERIES_COLORS)]
        end = paused_at or time.time()
        with station.lock:
            start = station.history.start or end
            series = {
                key: [(t - start, value) for t, value in station.history.points(key, end - window) if t <= end]
                for key in shown
            }
            assigned = colors.assign(shown)
        # The line grows from the left until it fills the window, then scrolls.
        left = max(0.0, end - start - window)
        figure = build_figure(series, assigned, (left, left + window), axes == "separate")
        table = _table(series, assigned)
        if len(keys) > len(shown):
            table = [html.P(f"Showing the first {len(shown)} values. Remove some to see the others."), table]
        return figure, table

    @app.callback(
        Output("paused-at", "data"),
        Output("pause-graph", "children"),
        Input("pause-graph", "n_clicks"),
        State("paused-at", "data"),
        prevent_initial_call=True,
    )
    def toggle_pause(_, paused_at):
        return (None, "Pause") if paused_at else (time.time(), "Resume")

    @app.callback(Output("download-csv", "data"), Input("export-csv", "n_clicks"), prevent_initial_call=True)
    def export_csv(_):
        with station.lock:
            rows = station.history.rows()
        if len(rows) == 1:
            station.notify("There is no telemetry to export yet")
            raise PreventUpdate
        output = io.StringIO()
        csv.writer(output).writerows(rows)
        return dcc.send_string(output.getvalue(), time.strftime("telemetry-%Y%m%d-%H%M%S.csv"))

    @app.callback(Input("clear-graph", "n_clicks"), prevent_initial_call=True)
    def clear(_):
        with station.lock:
            station.history.clear()


def thin(points: list[tuple[float, float]], limit: int = MAX_POINTS) -> list[tuple[float, float]]:
    """Reduce a series to about `limit` points, keeping every bucket's lowest and highest value."""
    if len(points) <= limit:
        return points
    size = -(-len(points) * 2 // limit)
    kept: list[tuple[float, float]] = []
    for index in range(0, len(points), size):
        bucket = points[index : index + size]
        extremes = {min(bucket, key=lambda p: p[1]), max(bucket, key=lambda p: p[1])}
        kept += sorted(extremes)
    return kept


def build_figure(
    series: dict[str, list[tuple[float, float]]],
    colors: dict[str, str],
    time_range: tuple[float, float],
    separate: bool,
) -> go.Figure:
    rows = max(1, len(series)) if separate else 1
    figure = make_subplots(rows=rows, cols=1, shared_xaxes=True, vertical_spacing=0.06 / rows)
    for index, (key, points) in enumerate(series.items()):
        points = thin(points)
        figure.add_trace(
            go.Scatter(
                x=[t for t, _ in points],
                y=[value for _, value in points],
                name=key,
                mode="lines",
                line={"color": colors[key], "width": 2},
                hovertemplate="%{y:.4~g}",
            ),
            row=index + 1 if separate else 1,
            col=1,
        )
        if separate:
            figure.update_yaxes(title={"text": key, "font": {"color": INK}}, row=index + 1, col=1)

    figure.update_xaxes(
        range=time_range, gridcolor=GRID, linecolor=AXIS, zeroline=False, tickfont={"color": MUTED}, ticksuffix=" s"
    )
    figure.update_yaxes(gridcolor=GRID, zeroline=False, tickfont={"color": MUTED}, automargin=True)
    figure.update_layout(
        font={"family": FONT, "size": 13, "color": INK},
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        margin={"l": 48, "r": 16, "t": 16, "b": 32},
        showlegend=not separate and len(series) > 1,
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 0},
        hovermode="x unified",
        hoversubplots="axis",
        uirevision="keep",  # keep the user's zoom while new data arrives
    )
    if not any(series.values()):
        message = "No recent data for these values" if series else "Choose telemetry values to graph them"
        figure.add_annotation(
            text=message, showarrow=False, x=0.5, y=0.5, xref="paper", yref="paper", font={"size": 15, "color": MUTED}
        )
        figure.update_yaxes(showticklabels=False)
    return figure


def _table(series: dict[str, list[tuple[float, float]]], colors: dict[str, str]) -> html.Table | None:
    rows = []
    for key, points in series.items():
        values = [value for _, value in points]
        cells = [f"{v:.4g}" for v in (values[-1], min(values), max(values))] if values else ["–"] * 3
        swatch = html.Span(className="swatch", style={"background": colors[key]})
        rows.append(html.Tr([html.Th([swatch, key], scope="row"), *(html.Td(cell) for cell in cells)]))
    if not rows:
        return None
    head = html.Thead(html.Tr([html.Th(title, scope="col") for title in ("Value", "Latest", "Lowest", "Highest")]))
    return html.Table([head, html.Tbody(rows)], className="values-table")
