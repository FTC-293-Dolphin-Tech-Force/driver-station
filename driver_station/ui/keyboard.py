"""Keyboard: choose which key stands for which gamepad input."""

from __future__ import annotations

import time

from dash import ALL, Dash, Input, Output, ctx, dcc, html
from dash.exceptions import PreventUpdate

from ..gamepads import GamepadManager
from ..keymap import INPUTS, KeyMapError, input_label
from ..station import Station

HELP = "Click a key, then press the one to use instead. Esc cancels."


def layout(_: Station) -> html.Div:
    return html.Div(
        children=[
            # Set by assets/station.js when a key is pressed for an input: {user, input, key, printed, at}
            dcc.Store(id="captured-key"),
            dcc.Store(id="key-maps-changed"),
            # Messages take the place of this text, so that the keys never move under the pointer.
            html.Div(HELP, id="key-message", className="page-message", role="status"),
            html.Div(id="key-maps", className="key-maps"),
        ],
    )


def _row(gamepads: GamepadManager, user: int, name: str, label: str) -> html.Div:
    key = gamepads.key_maps.maps[user].get(name)
    target = f"{input_label(name)} on gamepad {user}"
    return html.Div(
        className="key-row",
        children=[
            html.Span(label),
            # assets/station.js reads the user and the input from this id.
            html.Button(
                gamepads.key_maps.label(key) if key else "None",
                id={"type": "key-button", "user": user, "input": name},
                className="quiet key-button" if key else "quiet key-button unset",
                title=f"Change the key for {target}",
            ),
            html.Button(
                "×",
                id={"type": "key-clear", "user": user, "input": name},
                className="quiet key-clear",
                title=f"Remove the key for {target}",
                disabled=key is None,
            ),
        ],
    )


def _card(gamepads: GamepadManager, user: int) -> html.Section:
    return html.Section(
        className="card",
        children=[
            html.Div(
                className="card-header",
                children=[
                    html.H2(f"Gamepad {user}"),
                    dcc.ConfirmDialogProvider(
                        html.Button("Reset to defaults", className="quiet"),
                        id={"type": "keys-reset", "user": user},
                        message=f"Give gamepad {user} the default keys? Your changes to it will be lost.",
                    ),
                ],
            ),
            html.Div(
                className="key-groups",
                children=[
                    html.Div([html.H3(group), *(_row(gamepads, user, name, label) for name, label in inputs.items())])
                    for group, inputs in INPUTS.items()
                ],
            ),
        ],
    )


def _sharing(gamepads: GamepadManager) -> str:
    shared = gamepads.key_maps.shared()
    if not shared:
        return "The gamepads share no keys, so both can be the keyboard at the same time."
    names = ", ".join(gamepads.key_maps.label(key) for key in shared) if len(shared) <= 8 else f"{len(shared)} keys"
    return f"The gamepads share {names}, so only one of them can be the keyboard at a time."


def register(app: Dash, station: Station, gamepads: GamepadManager) -> None:
    @app.callback(Output("key-maps", "children"), Input("key-maps-changed", "data"))
    def show(_):
        with station.lock:
            return [
                html.P(_sharing(gamepads), className="key-sharing muted"),
                _card(gamepads, 1),
                _card(gamepads, 2),
            ]

    @app.callback(
        Output("key-maps-changed", "data"),
        Output("key-message", "children"),
        Input("captured-key", "data"),
        Input({"type": "key-clear", "user": ALL, "input": ALL}, "n_clicks"),
        Input({"type": "keys-reset", "user": ALL}, "submit_n_clicks"),
        prevent_initial_call=True,
    )
    def change(captured, *_):
        # The buttons also trigger this when they first appear.
        if not ctx.triggered[0]["value"]:
            raise PreventUpdate
        trigger = ctx.triggered_id
        try:
            if trigger == "captured-key":
                message = gamepads.assign_key(
                    captured["user"], captured["input"], captured["key"], captured.get("printed", "")
                )
            elif trigger["type"] == "key-clear":
                message = gamepads.clear_key(trigger["user"], trigger["input"])
            else:
                message = gamepads.reset_keys(trigger["user"])
        except KeyMapError as error:
            message = str(error)
        return time.time(), message
