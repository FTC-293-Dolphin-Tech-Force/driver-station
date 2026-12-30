"""Configuration: manage and edit the robot's hardware configuration files."""

from __future__ import annotations

import base64
import binascii
import xml.etree.ElementTree as ET
from typing import Any

from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

from .. import hardware_config as hw
from ..link import LinkError
from ..station import Station

REFRESH_INTERVAL_MS = 500
_MIN_I2C_ROWS = 3
_NO_BUS = -1


def layout(_: Station) -> html.Div:
    return html.Div(
        className="config-page",
        children=[
            dcc.Interval(id="config-interval", interval=REFRESH_INTERVAL_MS),
            # The configuration being edited: {"name": ..., "xml": ...}
            dcc.Store(id="config-draft"),
            dcc.Store(id="config-shown"),
            dcc.Download(id="download-config"),
            html.Div(id="config-message", className="page-message", role="status"),
            html.Section(
                id="config-files",
                className="card",
                children=[
                    html.Div(
                        className="card-header",
                        children=[
                            html.H2("Configurations"),
                            html.Button("New", id="config-new"),
                            dcc.Upload(html.Button("Import", className="quiet"), id="config-import", accept=".xml"),
                        ],
                    ),
                    html.Div(id="config-list"),
                ],
            ),
            html.Section(
                id="config-editor",
                className="card",
                hidden=True,
                children=[
                    html.Div(
                        className="card-header",
                        children=[
                            dcc.Input(id="config-name", type="text", placeholder="Configuration name"),
                            html.Button("Save", id="config-save"),
                            html.Button("Scan", id="config-scan", className="quiet"),
                            html.Button("Cancel", id="config-cancel", className="quiet"),
                        ],
                    ),
                    html.Div(id="config-devices"),
                ],
            ),
        ],
    )


# File list


def _file_rows(files: list[dict[str, Any]], active: str | None, connected: bool, idle: bool) -> list | html.P:
    if not connected:
        return html.P("Connect to the robot to see its configurations.", className="muted")
    if not files:
        return html.P("The robot has no configurations yet.", className="muted")

    rows = []
    for file in files:
        name = file["name"]

        def button(action: str, label: str, name=name, **kwargs) -> html.Button:
            return html.Button(label, id={"type": "config-action", "action": action, "name": name}, className="quiet", **kwargs)

        rows.append(
            html.Div(
                className="config-row",
                children=[
                    html.Span(name, className="config-name"),
                    html.Span("Active", className="badge") if name == active else None,
                    button("activate", "Activate", disabled=not idle or name == active),
                    button("edit", "Edit"),
                    button("export", "Export"),
                    dcc.ConfirmDialogProvider(
                        html.Button("Delete", className="quiet danger", disabled=file.get("location") == "RESOURCE"),
                        id={"type": "config-delete", "name": name},
                        message=f"Delete the configuration “{name}” from the robot? This cannot be undone.",
                    ),
                ],
            )
        )
    return rows


# Editor


def _slot_id(kind: str, path: str, flavor: str, port: int, bus: int) -> dict[str, Any]:
    return {"type": kind, "path": path, "flavor": flavor, "port": port, "bus": bus}


def _port_rows(hub: ET.Element, path: str, flavor: str, ports: int, bus: int, types: dict) -> list[html.Div]:
    options = sorted(
        ({"label": entry.get("name") or tag, "value": tag} for tag, entry in types.items() if entry.get("flavor") == flavor),
        key=lambda option: option["label"].casefold(),
    )
    rows = []
    for port in range(ports):
        device = hw.find_device(hub, flavor, port, None if bus == _NO_BUS else bus, types)
        rows.append(
            html.Div(
                className="port-row",
                children=[
                    html.Span(port, className="port-number"),
                    dcc.Dropdown(
                        id=_slot_id("config-tag", path, flavor, port, bus),
                        options=options,
                        value=device.tag if device is not None else None,
                        placeholder="Nothing",
                    ),
                    dcc.Input(
                        id=_slot_id("config-port-name", path, flavor, port, bus),
                        type="text",
                        value=device.get("name") if device is not None else "",
                        placeholder="Name in code",
                    ),
                ],
            )
        )
    return rows


def _hub_editor(hub: ET.Element, path: str, types: dict, is_open: bool) -> html.Details:
    groups = [
        html.Div([html.H4(group.title), *_port_rows(hub, path, group.flavor, group.ports, _NO_BUS, types)])
        for group in hw.HUB_PORTS.get(hub.tag, [])
    ]
    if hub.tag == hw.LYNX_MODULE:
        for bus in range(hw.I2C_BUSES):
            used = [hw.port_of(d) for d in hw.devices_of(hub, hw.I2C, types) if d.get("bus", "0") == str(bus)]
            count = max(_MIN_I2C_ROWS, max(used, default=-1) + 2)
            groups.append(html.Div([html.H4(f"I²C bus {bus}"), *_port_rows(hub, path, hw.I2C, count, bus, types)]))

    other = [f"{child.get('name')} ({child.tag})" for child in hub if child.tag not in types]
    return html.Details(
        open=is_open,
        children=[
            html.Summary(f"{hub.get('name') or hub.tag}, address {hub.get('port', '?')}"),
            _name_row("Hub name", hub, path),
            html.Div(groups, className="port-groups"),
            html.P("Kept as they are: " + ", ".join(other), className="muted") if other else None,
        ],
    )


def _name_row(label: str, element: ET.Element, path: str) -> html.Div:
    name_input = dcc.Input(id={"type": "config-device-name", "path": path}, type="text", value=element.get("name", ""))
    remove = html.Button("Remove", id={"type": "config-remove", "path": path}, className="quiet danger")
    return html.Div([html.Label(label), name_input, remove], className="setting")


def _device_editors(root: ET.Element, types: dict) -> list:
    if not len(root):
        return [html.P("No devices yet. Press Scan to find what is attached to the robot.", className="muted")]
    editors = []
    for index, device in enumerate(root):
        path = str(index)
        children = [
            html.H3([device.get("name"), html.Span(device.get("serialNumber", ""), className="muted serial")]),
            _name_row("Device name", device, path),
        ]
        if device.tag == hw.ETHERNET_DEVICE:
            address = dcc.Input(id={"type": "config-ip", "path": path}, type="text", value=device.get("ipAddress", ""))
            children.append(html.Div([html.Label("IP address"), address], className="setting"))
        children += [_hub_editor(hub, f"{path}/{i}", types, is_open=i == 0) for i, hub in enumerate(device)]
        editors.append(html.Div(children, className="usb-device"))
    return editors


def _apply_edits(xml: str, types: dict, tags: dict, port_names: dict, device_names: dict, addresses: dict) -> ET.Element:
    """Combine the draft with what is currently in the form fields."""
    root = hw.parse(xml)
    for path, name in device_names.items():
        hw.element_at(root, path).set("name", (name or "").strip())
    for path, address in addresses.items():
        hw.element_at(root, path).set("ipAddress", (address or "").strip())
    for (path, flavor, port, bus), tag in tags.items():
        hub = hw.element_at(root, path)
        name = port_names[path, flavor, port, bus]
        if name and name.strip() and not tag:
            raise hw.ConfigError(f"Choose a device type for “{name.strip()}” on {hub.get('name')}, port {port}.")
        hw.set_device(hub, flavor, port, None if bus == _NO_BUS else bus, tag, name, types)
    return root


def register(app: Dash, station: Station) -> None:
    @app.callback(
        Output("config-list", "children"),
        Output("config-shown", "data"),
        Input("config-interval", "n_intervals"),
        State("config-shown", "data"),
    )
    def refresh_files(_, shown):
        with station.lock:
            files = [dict(file) for file in station.configurations]
            active = (station.active_configuration or {}).get("name")
            state = [files, active, station.link.connected, not station.op_mode_active]
        if state == shown:
            raise PreventUpdate
        return _file_rows(*state), state

    @app.callback(
        Output("config-files", "hidden"),
        Output("config-editor", "hidden"),
        Output("config-name", "value"),
        Output("config-devices", "children"),
        Input("config-draft", "data"),
    )
    def show_draft(draft):
        if not draft:
            return False, True, "", None
        with station.lock:
            types = dict(station.device_types)
        return True, False, draft["name"], _device_editors(hw.parse(draft["xml"]), types)

    def find_file(name: str) -> dict[str, Any]:
        with station.lock:
            file = next((file for file in station.configurations if file["name"] == name), None)
        if file is None:
            raise LinkError(f"The robot no longer has a configuration called “{name}”.")
        return file

    @app.callback(
        Output("config-draft", "data"),
        Output("download-config", "data"),
        Output("config-message", "children"),
        Input({"type": "config-action", "action": ALL, "name": ALL}, "n_clicks"),
        Input({"type": "config-delete", "name": ALL}, "submit_n_clicks"),
        prevent_initial_call=True,
    )
    def file_action(*_):
        # Rows also trigger this when they first appear.
        if not ctx.triggered[0]["value"]:
            raise PreventUpdate
        name = ctx.triggered_id["name"]
        action = ctx.triggered_id.get("action", "delete")
        try:
            file = find_file(name)
            if action == "activate":
                station.activate_configuration(file)
                return no_update, no_update, f"Activated “{name}”. The robot restarts to use it."
            if action == "delete":
                station.delete_configuration(file)
                return no_update, no_update, f"Deleted “{name}”."
            xml = station.request_configuration(file)
            hw.parse(xml)
            if action == "export":
                return no_update, dcc.send_string(xml, f"{name}.xml"), ""
            return {"name": name, "xml": xml}, no_update, ""
        except (LinkError, hw.ConfigError) as error:
            return no_update, no_update, str(error)

    @app.callback(
        Output("config-draft", "data", allow_duplicate=True),
        Output("config-message", "children", allow_duplicate=True),
        Output("config-import", "contents"),
        Input("config-new", "n_clicks"),
        Input("config-import", "contents"),
        State("config-import", "filename"),
        prevent_initial_call=True,
    )
    def open_draft(_, contents, filename):
        if ctx.triggered_id == "config-new":
            return {"name": "", "xml": hw.serialize(hw.new_config())}, "", None
        if not contents:
            raise PreventUpdate
        try:
            xml = base64.b64decode(contents.split(",", 1)[1]).decode("utf-8-sig")
            root = hw.parse(xml)
            hw.validate(root)
        except (binascii.Error, UnicodeDecodeError):
            return no_update, "The file is not a robot configuration.", None
        except hw.ConfigError as error:
            return no_update, str(error), None
        draft = {"name": filename.removesuffix(".xml"), "xml": hw.serialize(root)}
        return draft, "Check the imported configuration, then save it to the robot.", None

    form = [
        State({"type": kind, "path": ALL, "flavor": ALL, "port": ALL, "bus": ALL}, prop)
        for kind in ("config-tag", "config-port-name")
        for prop in ("id", "value")
    ] + [State({"type": kind, "path": ALL}, prop) for kind in ("config-device-name", "config-ip") for prop in ("id", "value")]

    @app.callback(
        Output("config-draft", "data", allow_duplicate=True),
        Output("config-message", "children", allow_duplicate=True),
        Input("config-save", "n_clicks"),
        Input("config-scan", "n_clicks"),
        Input("config-cancel", "n_clicks"),
        Input({"type": "config-remove", "path": ALL}, "n_clicks"),
        State("config-draft", "data"),
        State("config-name", "value"),
        *form,
        running=[
            (Output("config-save", "disabled"), True, False),
            (Output("config-scan", "disabled"), True, False),
            (Output("config-scan", "children"), "Working…", "Scan"),
        ],
        prevent_initial_call=True,
    )
    def edit_draft(
        _save, _scan, _cancel, _remove, draft, name, tag_ids, tags, port_ids, port_names, name_ids, names, ip_ids, ips
    ):
        # Remove buttons also trigger this when they first appear.
        if not ctx.triggered[0]["value"]:
            raise PreventUpdate
        if ctx.triggered_id == "config-cancel" or not draft:
            return None, ""

        def slot(component_id: dict) -> tuple:
            return tuple(component_id[field] for field in ("path", "flavor", "port", "bus"))

        with station.lock:
            types = dict(station.device_types)
        try:
            root = _apply_edits(
                draft["xml"],
                types,
                {slot(component_id): tag for component_id, tag in zip(tag_ids, tags)},
                {slot(component_id): value for component_id, value in zip(port_ids, port_names)},
                {component_id["path"]: value for component_id, value in zip(name_ids, names)},
                {component_id["path"]: value for component_id, value in zip(ip_ids, ips)},
            )
            if ctx.triggered_id == "config-scan":
                message = _add_attached_hardware(station, root)
                return {"name": name or "", "xml": hw.serialize(root)}, message
            if ctx.triggered_id != "config-save":
                removed = hw.remove_at(root, ctx.triggered_id["path"])
                message = f"Removed “{removed.get('name')}”. Save to keep the change."
                return {"name": name or "", "xml": hw.serialize(root)}, message
            name = hw.validate_name(name or "")
            hw.validate(root)
            station.save_configuration(name, hw.serialize(root))
        except (LinkError, hw.ConfigError) as error:
            return no_update, str(error)
        return None, f"Saved and activated “{name}”. The robot restarts to use it."


def _add_attached_hardware(station: Station, root: ET.Element) -> str:
    """Scan the robot, add what is new to the draft, and report what is configured but not attached."""
    found = station.scan_usb_devices()
    before = sum(1 for _ in root.iter())
    for serial_number, kind in found:
        device = hw.add_usb_device(root, serial_number, kind)
        if device is not None and device.tag == hw.LYNX_USB_DEVICE:
            hw.add_modules(device, station.discover_modules(serial_number))

    attached = {serial_number for serial_number, _ in found}
    missing = [device.get("name", "") for device in root if device.get("serialNumber") not in attached]
    added = sum(1 for _ in root.iter()) - before
    message = "Scan finished. New hardware was added below." if added else "Scan finished. Nothing new was found."
    return message + (f" Not attached: {', '.join(missing)}." if missing else "")
