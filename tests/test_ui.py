"""The browser interface, driven through the same HTTP requests a browser makes."""

import base64
import json
import time

import pytest
from conftest import wait_for
from dash import no_update

from driver_station.gamepads import GamepadManager
from driver_station.ui import create_app
from driver_station.ui.app import PAGES
from driver_station.ui.field import HALF, find_key, robot_shapes
from driver_station.ui.graphing import MAX_POINTS, SERIES_COLORS, SeriesColors, build_figure, thin
from driver_station.ui.value_picker import updated_picker

HOST = "http://127.0.0.1:8050"


class NoControllers:
    def poll(self, *_):
        return {}


class Browser:
    """Keeps component properties and runs the callbacks they trigger, as Dash's own front end does."""

    def __init__(self, app):
        self.client = app.server.test_client()
        self.callbacks = self.client.get("/_dash-dependencies", base_url=HOST).get_json()
        self.properties = {}

    def set(self, component_id, prop, value):
        """Change a property, run what depends on it, and return the properties that changed."""
        key = self._key(component_id), prop
        self.properties[key] = value
        changed = {}
        for callback in self.callbacks:
            if any(self._matches(dependency, *key) for dependency in callback["inputs"]):
                changed |= self._run(callback, key)
        self.properties |= changed
        return {f"{changed_id}.{changed_prop}": new for (changed_id, changed_prop), new in changed.items()}

    @staticmethod
    def _key(component_id):
        if isinstance(component_id, dict):
            return json.dumps(component_id, sort_keys=True, separators=(",", ":"))
        return component_id

    @staticmethod
    def _matches(dependency, component_id, prop):
        if dependency["property"] != prop:
            return False
        if not dependency["id"].startswith("{"):
            return dependency["id"] == component_id
        if not component_id.startswith("{"):
            return False
        pattern, actual = json.loads(dependency["id"]), json.loads(component_id)
        return pattern.keys() == actual.keys() and all(v in (["ALL"], actual[k]) for k, v in pattern.items())

    def _resolve(self, dependency):
        prop = dependency["property"]
        if not dependency["id"].startswith("{"):
            return {"id": dependency["id"], "property": prop, "value": self.properties.get((dependency["id"], prop))}
        return [
            {"id": json.loads(component_id), "property": prop, "value": value}
            for (component_id, property_name), value in self.properties.items()
            if self._matches(dependency, component_id, property_name)
        ]

    def _run(self, callback, trigger):
        output = callback["output"]
        names = output.strip(".").split("...") if output.startswith("..") else [output] if output else []
        outputs = [dict(zip(("id", "property"), name.rsplit(".", 1))) for name in names]
        response = self.client.post(
            "/_dash-update-component",
            base_url=HOST,
            json={
                "output": output,
                "outputs": outputs if output.startswith("..") else outputs[0] if outputs else None,
                "inputs": [self._resolve(dependency) for dependency in callback["inputs"]],
                "state": [self._resolve(dependency) for dependency in callback["state"]],
                "changedPropIds": [".".join(trigger)],
            },
        )
        assert response.status_code in (200, 204), response.text
        updates = response.get_json()["response"] if response.status_code == 200 else {}
        return {(component_id, prop): value for component_id, props in updates.items() for prop, value in props.items()}


@pytest.fixture
def gamepads(station):
    return GamepadManager(station, NoControllers())


@pytest.fixture
def app(station, gamepads):
    app = create_app(station, gamepads)
    yield app
    # Callbacks report failures to the user instead of raising, so look for such a report.
    assert not (station.notice and "Something went wrong" in station.notice.text), station.notice.text


@pytest.fixture
def browser(app):
    return Browser(app)


def show(browser, components):
    """Record the ids and properties of newly rendered components."""
    if isinstance(components, list):
        for component in components:
            show(browser, component)
    elif isinstance(components, dict) and "props" in components:
        props = components["props"]
        if "id" in props:
            for name, value in props.items():
                browser.properties[Browser._key(props["id"]), name] = value
            browser.properties.setdefault((Browser._key(props["id"]), "n_clicks"), None)
        show(browser, props.get("children"))


# Frame


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders(browser, path):
    changed = browser.set("url", "pathname", path)
    show(browser, changed["page.children"])
    active = [name for name, value in changed.items() if value == "nav-link active"]
    assert active == [f"nav-{path.strip('/') or 'control'}.className"]


def test_status_bar(browser, station):
    wait_for(lambda: station.battery)
    changed = browser.set("status-interval", "n_intervals", 1)
    assert changed["robot-status.children"] == "Ready"
    assert changed["toggle-link.children"] == "Disconnect"
    browser.set("toggle-link", "n_clicks", 1)
    assert browser.set("status-interval", "n_intervals", 2)["robot-status.children"] == "Disconnected"


def test_other_hosts_are_refused(app):
    client = app.server.test_client()
    assert client.get("/", base_url="http://evil.example:8050").status_code == 403
    assert client.get("/", base_url="http://localhost:8050").status_code == 200


def test_open_windows_are_counted(app, station):
    windows = station._windows
    response = app.server.test_client().get("/station/alive", base_url=HOST)
    stream = iter(response.response)
    next(stream)
    assert station._windows == windows + 1
    response.close()
    assert station._windows == windows


def test_keys_must_be_sent_as_json(app):
    client = app.server.test_client()
    message = {"client": "a", "sequence": 0, "keys": ["KeyW"]}
    assert client.post("/station/keys", base_url=HOST, json=message).status_code == 204
    assert client.post("/station/keys", base_url=HOST, data=json.dumps(message)).status_code == 415


def test_team_logo_and_sponsor_are_shown(browser):
    page = browser.client.get("/", base_url=HOST).get_data(as_text=True)
    assert "<title>293 Driver Station</title>" in page and "/assets/team-mark.svg" in page
    frame = str(browser.client.get("/_dash-layout", base_url=HOST).get_json())
    assert "/assets/team-logo.svg" in frame and "Cape Henry Collegiate" in frame
    for name in ("team-logo.svg", "team-mark.svg"):
        response = browser.client.get(f"/assets/{name}", base_url=HOST)
        assert response.status_code == 200 and response.mimetype == "image/svg+xml"


# Robot control


def test_running_an_op_mode(browser, station):
    assert browser.set("pick-teleop", "value", "Mecanum Drive")["pick-teleop.value"] is None
    browser.set("init", "n_clicks", 1)
    wait_for(lambda: station.can_start)
    browser.set("start", "n_clicks", 1)
    wait_for(lambda: "Status : Running" in station.telemetry)
    changed = browser.set("control-interval", "n_intervals", 1)
    assert changed["selected-op-mode.children"] == "Mecanum Drive"
    assert (changed["init.disabled"], changed["start.disabled"], changed["stop.disabled"]) == (True, True, False)
    assert "Status : Running" in changed["telemetry.children"]
    browser.set("stop", "n_clicks", 1)
    wait_for(lambda: not station.op_mode_active)


def test_crash_is_shown_until_the_next_init(browser, station):
    browser.set("pick-teleop", "value", "Crash Test")
    browser.set("init", "n_clicks", 1)
    wait_for(lambda: station.can_start)
    browser.set("start", "n_clicks", 1)
    wait_for(lambda: station.stack_trace and station.system_message)
    changed = browser.set("control-interval", "n_intervals", 1)
    assert changed["stack-trace.hidden"] is False and "NullPointerException" in changed["stack-trace-text.children"]
    assert changed["system-message.className"] == "system-message error"

    wait_for(lambda: station.can_init)
    browser.set("init", "n_clicks", 2)
    wait_for(lambda: station.can_start)
    changed = browser.set("control-interval", "n_intervals", 2)
    assert changed["stack-trace.hidden"] is True and changed["system-message.hidden"] is True


def test_timer_options(browser, station):
    browser.set("timer-options", "value", ["use_for_teleop"])
    assert station.timer.use_for_teleop and not station.timer.use_for_autonomous


def test_graph_can_be_shown_beside_the_telemetry(browser, telemetry):
    show(browser, browser.set("url", "pathname", "/")["page.children"])
    assert ("graph", "figure") not in browser.properties
    show(browser, browser.set("show-graph", "value", ["graph"])["control-graph.children"])
    changed = browser.set("graph-keys", "value", ["speed"])
    assert [trace["name"] for trace in changed["graph.figure"]["data"]] == ["speed"]
    assert browser.set("show-graph", "value", [])["control-graph.children"] is None


# Keyboard


@pytest.fixture
def key_page(browser):
    show(browser, browser.set("url", "pathname", "/keyboard")["page.children"])
    show_keys(browser)
    return browser


def show_keys(browser):
    show(browser, browser.set("key-maps-changed", "data", time.time())["key-maps.children"])


def key_button(user, name):
    return json.dumps({"input": name, "type": "key-button", "user": user}, separators=(",", ":")), "children"


def test_changing_keys(key_page, gamepads):
    captured = {"user": 2, "input": "a", "key": "KeyW", "printed": "w", "at": 1}
    changed = key_page.set("captured-key", "data", captured)
    assert changed["key-message.children"] == (
        "Gamepad 2: W is now A. The left stick up input no longer has a key."
    )
    show_keys(key_page)
    shown = [key_page.properties[key_button(user, name)] for user in (1, 2) for name in ("a", "left_stick_up")]
    assert shown == ["Space", "W", "W", "None"]

    key_page.set({"type": "key-clear", "user": 2, "input": "a"}, "n_clicks", 1)
    assert "a" not in gamepads.key_maps.maps[2]
    key_page.set({"type": "keys-reset", "user": 2}, "submit_n_clicks", 1)
    assert gamepads.key_maps.maps[2] == gamepads.key_maps.maps[1]

    changed = key_page.set("captured-key", "data", captured | {"key": "ControlLeft"})
    assert changed["key-message.children"] == "Control Left cannot be used for a gamepad input."


def test_newly_shown_key_buttons_do_nothing(key_page):
    assert key_page.set({"type": "key-clear", "user": 1, "input": "a"}, "n_clicks", None) == {}


def test_the_browser_is_told_which_keys_to_capture(browser, gamepads):
    gamepads.key_maps.maps[2] = {"a": "KeyP", "b": "F9"}
    browser.set("keyboard-2", "n_clicks", 1)
    changed = browser.set("status-interval", "n_intervals", 1)
    assert changed["keyboard-2.className"] == "keyboard-toggle active"
    assert changed["keyboard-2.data-keys"] == "KeyP F9"


def test_two_key_maps_drive_two_gamepads(app, robot, gamepads):
    gamepads.key_maps.maps[2] = {"y": "KeyP"}
    gamepads.set_keyboard(1, True)
    gamepads.set_keyboard(2, True)
    message = {"client": "a", "sequence": 0, "keys": ["Space", "KeyP"]}
    assert app.server.test_client().post("/station/keys", base_url=HOST, json=message).status_code == 204
    gamepads.poll(time.monotonic())
    wait_for(lambda: robot.gamepads[1].a and robot.gamepads[2].y)
    assert not robot.gamepads[1].y and not robot.gamepads[2].a


# Configuration


@pytest.fixture
def editor(browser):
    """The Competition configuration, open for editing."""
    changed = browser.set("config-interval", "n_intervals", 1)
    show(browser, changed["config-list.children"])
    changed = browser.set(action("edit"), "n_clicks", 1)
    open_editor(browser, changed["config-draft.data"])
    return browser


def action(name, configuration="Competition"):
    return {"type": "config-action", "action": name, "name": configuration}


def open_editor(browser, draft):
    browser.properties = {key: value for key, value in browser.properties.items() if not key[0].startswith("{")}
    changed = browser.set("config-draft", "data", draft)
    show(browser, changed["config-devices.children"])


def slot(kind, flavor, port, path="0/0", bus=-1):
    return {"type": kind, "path": path, "flavor": flavor, "port": port, "bus": bus}


def test_edit_scan_and_save(editor, station, robot):
    editor.set(slot("config-tag", "SERVO", 1), "value", "Servo")
    editor.set(slot("config-port-name", "SERVO", 1), "value", " wrist ")
    changed = editor.set("config-scan", "n_clicks", 1)
    assert changed["config-message.children"].startswith("Scan finished. New hardware was added")
    xml = changed["config-draft.data"]["xml"]
    assert 'name="wrist"' in xml and "Webcam" in xml and "Expansion Hub 2" in xml

    open_editor(editor, changed["config-draft.data"])
    changed = editor.set({"type": "config-remove", "path": "1"}, "n_clicks", 1)
    assert "Webcam" not in changed["config-draft.data"]["xml"]

    open_editor(editor, changed["config-draft.data"])
    editor.set("config-name", "value", "Practice")
    changed = editor.set("config-save", "n_clicks", 1)
    assert changed["config-draft.data"] is None, changed["config-message.children"]
    wait_for(lambda: station.active_configuration["name"] == "Practice")
    assert 'name="wrist"' in station.request_configuration(station.active_configuration)


def test_a_named_port_needs_a_type(editor):
    editor.set(slot("config-port-name", "SERVO", 1), "value", "wrist")
    changed = editor.set("config-save", "n_clicks", 1)
    assert changed == {"config-message.children": "Choose a device type for “wrist” on Control Hub, port 1."}


def test_newly_shown_buttons_do_nothing(editor):
    assert editor.set({"type": "config-remove", "path": "0"}, "n_clicks", None) == {}
    assert editor.set(action("activate"), "n_clicks", None) == {}


def test_delete(browser, station):
    browser.set({"type": "config-delete", "name": "Competition"}, "submit_n_clicks", 1)
    wait_for(lambda: not any(file["name"] == "Competition" for file in station.configurations))


WEBCAM_ONLY = b'<Robot type="FirstInspires-FTC"><Webcam name="Webcam 1" serialNumber="CAM1" /></Robot>'


@pytest.mark.parametrize(
    ("content", "opens"),
    [(WEBCAM_ONLY, True), (b'<Robot type="FirstInspires-FTC" />', False), (b"<html/>", False), (b"\xff\xfe\x00", False)],
)
def test_import(browser, content, opens):
    browser.properties["config-import", "filename"] = "Old bot.xml"
    data = "data:text/xml;base64," + base64.b64encode(content).decode()
    changed = browser.set("config-import", "contents", data)
    assert changed["config-import.contents"] is None
    assert changed.get("config-draft.data", {}).get("name") == ("Old bot" if opens else None)
    assert changed["config-message.children"]


# Graphing


@pytest.fixture
def telemetry(station):
    station.select("Mecanum Drive")
    station.init()
    wait_for(lambda: "x" in station.history.keys)


def test_graph_shows_the_chosen_values(browser, telemetry):
    browser.properties |= {("graph-window", "value"): 30, ("graph-axes", "value"): "shared"}
    changed = browser.set("graph-keys", "value", ["x", "y"])
    assert [trace["name"] for trace in changed["graph.figure"]["data"]] == ["x", "y"]
    assert changed["graph.figure"]["layout"]["xaxis"]["range"] == [0, 30]
    assert len(changed["graph-table.children"]["props"]["children"][1]["props"]["children"]) == 2

    paused = browser.set("pause-graph", "n_clicks", 1)
    assert paused["pause-graph.children"] == "Resume"
    assert "graph.figure" not in browser.set("graph-interval", "n_intervals", 5)


def test_csv_export(browser, telemetry):
    content = browser.set("export-csv", "n_clicks", 1)["download-csv.data"]["content"].splitlines()
    assert content[0].startswith("timestamp_ms,t_s,") and len(content) > 1


def test_long_series_keep_their_extremes():
    points = [(float(i), 0.0) for i in range(50_000)]
    points[12_345] = (12_345.0, 99.0)
    points[12_346] = (12_346.0, -99.0)
    thinned = thin(points)
    assert len(thinned) <= MAX_POINTS
    assert points[12_345] in thinned and points[12_346] in thinned
    assert thinned == sorted(thinned)
    assert thin(points[:10]) == points[:10]


def test_colors_stay_with_their_values():
    colors = SeriesColors()
    first = colors.assign(["a", "b", "c"])
    assert list(first.values()) == SERIES_COLORS[:3]
    assert colors.assign(["c", "d"]) == {"c": first["c"], "d": SERIES_COLORS[3]}
    # Past eight values, colours are taken from values that are no longer shown.
    many = [f"k{i}" for i in range(20)]
    for start in range(0, 20, 4):
        shown = many[start : start + 4] + ["c"]
        assigned = colors.assign(shown)
        assert len(set(assigned.values())) == 5 and assigned["c"] == first["c"]


def test_separate_graphs_have_their_own_axes():
    series = {"x": [(0.0, 1.0)], "y": [(0.0, 900.0)]}
    figure = build_figure(series, {"x": "#111111", "y": "#222222"}, (0, 30), separate=True)
    assert [trace.yaxis for trace in figure.data] == ["y", "y2"]
    assert (figure.layout.yaxis.title.text, figure.layout.yaxis2.title.text) == ("x", "y")


def test_saved_choice_outlives_missing_telemetry():
    assert updated_picker([], None, None, ["x"]) == (["x"], ["x"])  # restored before any telemetry
    assert updated_picker(["y"], ["x"], ["x"], ["x"]) == (["x", "y"], no_update)
    assert updated_picker([], ["x", "y"], "x", "x") == (["x"], no_update)  # history cleared
    assert updated_picker(["x"], ["x"], None, "x") == (no_update, no_update)  # not restored twice


# Field view


def test_position_values_are_found_by_name():
    assert find_key("x", None, ["X", "speed"]) == "X"
    assert find_key("heading", None, ["heading velocity", "Yaw"]) == "Yaw"
    assert find_key("x", "pose.x", ["x"]) == "pose.x"
    assert find_key("y", None, ["yellow"]) is None


def test_robot_outline_turns_with_the_heading():
    front = robot_shapes(1, 0, 0)[1]["path"]
    assert front == "M1.0000,0.0000 L1.2286,0.0000"
    assert robot_shapes(0, 0, 3.14159265 / 2)[1]["path"].endswith("L0.0000,0.2286")


def test_field_draws_the_robot(browser, station, telemetry):
    show(browser, browser.set("url", "pathname", "/field")["page.children"])
    browser.properties["field-origin", "value"] = "bottom left"
    figure = browser.set("field-interval", "n_intervals", 1)["field.figure"]
    shapes = next(op["params"]["value"] for op in figure["operations"] if op["location"] == ["layout", "shapes"])
    assert shapes[1]["path"].startswith(f"M{-HALF:.4f},{-HALF:.4f} ")
