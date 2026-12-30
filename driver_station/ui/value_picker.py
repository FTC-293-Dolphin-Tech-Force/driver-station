"""A menu of telemetry values that remembers its choice.

Dash's own persistence is no use here: a dropdown drops any choice that is not among its options, and there are no
options until the robot sends telemetry. So the choice is saved separately and always listed as an option.
"""

from __future__ import annotations

from typing import Any

from dash import Dash, Input, Output, State, dcc, html, no_update
from dash.exceptions import PreventUpdate

from ..station import Station


def value_picker(picker_id: str, placeholder: str, multi: bool = False, className: str = "") -> html.Div:
    return html.Div(
        className=className,
        children=[
            dcc.Store(id=_store_id(picker_id), storage_type="local"),
            dcc.Dropdown(id=picker_id, multi=multi, placeholder=placeholder),
        ],
    )


def _store_id(picker_id: str) -> str:
    return f"{picker_id}-saved"


def updated_picker(keys: list[str], options: list[str] | None, value: Any, saved: Any) -> tuple[Any, Any]:
    """The new options and value of a picker. Its options are None until the saved choice is restored."""
    restoring = options is None
    chosen = saved if restoring else value
    names = chosen if isinstance(chosen, list) else [chosen] if chosen else []
    new_options = sorted({*keys, *names}, key=str.casefold)
    return (
        no_update if new_options == options else new_options,
        chosen if restoring else no_update,
    )


def register_pickers(app: Dash, station: Station, interval_id: str, *picker_ids: str) -> None:
    @app.callback(
        *(Output(picker_id, "options") for picker_id in picker_ids),
        *(Output(picker_id, "value") for picker_id in picker_ids),
        Input(interval_id, "n_intervals"),
        *(State(picker_id, "options") for picker_id in picker_ids),
        *(State(picker_id, "value") for picker_id in picker_ids),
        *(State(_store_id(picker_id), "data") for picker_id in picker_ids),
    )
    def refresh(ticks, *states):
        if not ticks:
            raise PreventUpdate  # the browser loads the saved choices just after the page appears
        with station.lock:
            keys = station.history.keys
        count = len(picker_ids)
        updates = [updated_picker(keys, *states[index::count]) for index in range(count)]
        return [options for options, _ in updates] + [value for _, value in updates]

    for picker_id in picker_ids:

        @app.callback(
            Output(_store_id(picker_id), "data"),
            Input(picker_id, "value"),
            State(picker_id, "options"),
            prevent_initial_call=True,
        )
        def save(value, options):
            if options is None:
                raise PreventUpdate
            return value
