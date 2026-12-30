"""Pieces that need no robot."""

import pytest

from driver_station import hardware_config as hw
from driver_station.keymap import DEFAULT_KEYS, KeyMapError, KeyMaps
from driver_station.gamepads import GamepadManager, Reading
from driver_station.match_timer import MatchTimer, Phase, format_time
from driver_station.rumble import RumblePlayer, parse_rumble_effect
from driver_station.simulator import COMPETITION_CONFIG, DEVICE_TYPES
from driver_station.station import Station
from driver_station.telemetry import TelemetryHistory, display_text, numeric_values
from robocol import Gamepad, Telemetry

TYPES = {entry["xmlTag"]: entry for entry in DEVICE_TYPES}


# Telemetry


def test_numbers_are_found_in_telemetry():
    packet = Telemetry(
        data_strings={
            "$Robot$Battery$Level$": "12.5",
            "\0a": "x : 1.50",
            "\0b": "left : -2 | right : 3e2",
            "\0c": "arm : up : 007",
            "\0d": "time : 12:30",
            "\0e": "state : IDLE",
            "\0f": "two : 1\nlines : 2",
        },
        data_numbers={"raw": 0.5, "bad": float("nan")},
    )
    assert numeric_values(packet) == {"x": 1.5, "left": -2, "right": 300, "arm : up": 7, "two": 1, "lines": 2, "raw": 0.5}
    assert "12.5" not in display_text(packet)
    assert display_text(packet).splitlines()[0] == "x : 1.50"


def test_history_forgets_old_points_and_exports_rows():
    history = TelemetryHistory()
    history.add(Telemetry(data_strings={"a": "old : 1"}), 1000)
    history.add(Telemetry(data_strings={"a": "x : 1", "b": "y : 2"}), 1001)
    history.add(Telemetry(data_strings={"a": "x : 3"}), 1002)
    assert history.rows() == [
        ["timestamp_ms", "t_s", "old", "x", "y"],
        [1000000, 0, 1, "", ""],
        [1001000, 1, "", 1, 2],
        [1002000, 2, "", 3, ""],
    ]
    history.add(Telemetry(data_strings={"a": "x : 4"}), 1301.5)
    assert history.keys == ["x"]
    assert history.latest("x") == 4


# Timer and rumble


def test_timer_display():
    timer = MatchTimer()
    assert timer.seconds(0, "AUTONOMOUS", True) == 0
    timer.use_for_autonomous = timer.use_for_teleop = True
    assert timer.seconds(0, "AUTONOMOUS", True) == 150
    assert timer.seconds(0, "TELEOP", False) == 120
    timer.op_mode_started("AUTONOMOUS", now=100)
    assert format_time(timer.seconds(100.5, "AUTONOMOUS", False)) == "0:30"
    assert format_time(timer.seconds(129.9, "AUTONOMOUS", False)) == "0:01"
    assert timer.expired(129.9) is None
    assert timer.expired(130) is Phase.AUTONOMOUS
    assert timer.expired(131) is None


def test_rumble_steps_play_in_order():
    player = RumblePlayer()
    text = '{"user":1,"steps":[{"large":255,"small":0,"duration":100},{"large":0,"small":999,"duration":-1}]}'
    player.play(parse_rumble_effect(text), now=10)
    assert player.level(1, 10.05) == (255, 0)
    assert player.level(1, 500) == (0, 255)
    assert player.level(2, 10) == (0, 0)
    player.stop_all()
    assert player.level(1, 501) == (0, 0)


@pytest.mark.parametrize("text", ["", "[]", "null", '{"user":3,"steps":[]}', '{"user":1}', '{"user":1,"steps":[{}]}'])
def test_invalid_rumble_is_ignored(text):
    assert parse_rumble_effect(text) is None


# Gamepads


class FakeBackend:
    def __init__(self):
        self.pads = {}
        self.rumbles = []

    def poll(self):
        return {device: Reading(f"Pad {device}", packet) for device, packet in self.pads.items()}

    def rumble(self, *args):
        self.rumbles.append(args)


@pytest.fixture
def pads():
    backend = FakeBackend()
    station = Station([("127.0.0.1", 1)], ("127.0.0.1", 0))  # never started
    manager = GamepadManager(station, backend)

    def poll(now=0.0, **pads):
        backend.pads = {int(name[1:]): packet for name, packet in pads.items()}
        manager.poll(now)
        return [station.link._gamepads[user].packet for user in (1, 2)]

    return manager, backend, poll


def test_binding_hides_the_combination_until_released(pads):
    manager, backend, poll = pads
    assert poll(p7=Gamepad(left_stick_x=1))[0].at_rest(), "an unbound controller must do nothing"
    one, two = poll(p7=Gamepad(start=True, a=True))
    assert manager.slots[1].device == 7 and one.at_rest() and two.at_rest()
    assert poll(p7=Gamepad(a=True))[0].at_rest()
    assert poll(p7=Gamepad())[0].at_rest()
    assert poll(p7=Gamepad(a=True))[0].a
    assert backend.rumbles[0][0] == 7


def test_a_controller_moves_between_drivers(pads):
    manager, _, poll = pads
    poll(p1=Gamepad(start=True, a=True))
    poll(p1=Gamepad(start=True, b=True))
    assert manager.slots[1].device is None and manager.slots[2].device == 1
    poll(p1=Gamepad())
    one, two = poll(p1=Gamepad(x=True))
    assert one.at_rest() and two.x and two.user == 2


def test_unplugging_a_controller_releases_everything(pads):
    manager, _, poll = pads
    poll(p1=Gamepad(start=True, a=True))
    poll(p1=Gamepad())
    assert poll(p1=Gamepad(left_stick_y=-1))[0].left_stick_y == -1
    assert poll()[0].at_rest()
    assert manager.slots[1].device is None


def test_small_stick_movement_is_ignored(pads):
    _, _, poll = pads
    poll(p1=Gamepad(start=True, a=True))
    packet = poll(p1=Gamepad(left_stick_x=0.09, left_stick_y=-0.11))[0]
    assert (packet.left_stick_x, packet.left_stick_y) == (0, -0.11)


def test_keyboard(pads, monkeypatch):
    manager, _, poll = pads
    clock = [100.0]
    monkeypatch.setattr("driver_station.gamepads.time.monotonic", lambda: clock[0])
    manager.set_keyboard(1, True)
    manager.set_keys("tab", 2, ["KeyW", "KeyD", "Space", "KeyZ"])
    packet = poll(100.0)[0]
    assert (packet.left_stick_x, packet.left_stick_y, packet.a, packet.left_trigger) == (1, -1, True, 1)
    manager.set_keys("tab", 1, [])
    assert poll(100.1)[0].a, "an older request must not win"
    assert poll(100.6)[0].at_rest(), "silence from the browser releases every key"
    manager.set_keys("tab", 3, ["Space"])
    manager.set_keyboard(2, True)
    assert not manager.slots[1].keyboard
    assert all(packet.at_rest() for packet in poll(100.0))


def test_each_gamepad_has_its_own_keys(pads, monkeypatch):
    manager, _, poll = pads
    monkeypatch.setattr("driver_station.gamepads.time.monotonic", lambda: 100.0)
    manager.key_maps.maps[2] = {"left_stick_up": "Numpad8", "a": "Numpad0"}
    manager.set_keyboard(1, True)
    manager.set_keyboard(2, True)
    assert manager.slots[1].keyboard and manager.slots[2].keyboard
    manager.set_keys("tab", 0, ["KeyD", "Numpad8", "Numpad0"])
    one, two = poll(100.0)
    assert (one.left_stick_x, one.left_stick_y, one.a) == (1, 0, False)
    assert (two.left_stick_x, two.left_stick_y, two.a) == (0, -1, True)

    # No key may drive both, so the gamepad changed last keeps the keyboard.
    message = manager.assign_key(2, "b", "KeyD")
    assert "Gamepad 1: keyboard off, because both use D." in message
    assert not manager.slots[1].keyboard and manager.slots[2].keyboard


# Key maps


def test_a_key_stands_for_one_input_per_gamepad():
    maps = KeyMaps()
    assert maps.assign(1, "guide", "KeyG") is None
    assert maps.assign(1, "b", "Space") == "a"
    assert "a" not in maps.maps[1] and maps.maps[2]["a"] == "Space"
    assert maps.assign(1, "b", "Space") is None
    held = maps.gamepad(1, {"Space", "KeyG", "KeyW", "KeyS", "KeyC"})
    assert (held.a, held.b, held.guide, held.left_stick_y, held.right_trigger) == (False, True, True, 0, 1)
    maps.reset(1)
    assert maps.maps[1] == DEFAULT_KEYS


@pytest.mark.parametrize("key", ["Escape", "ControlLeft", "AltRight", "MetaLeft", "CapsLock", "", "Key W", "<b>"])
def test_unusable_keys_are_refused(key):
    maps = KeyMaps()
    with pytest.raises(KeyMapError):
        maps.assign(1, "a", key)
    with pytest.raises(KeyMapError):
        maps.assign(1, "seq_num", "KeyP")
    assert maps.maps[1] == DEFAULT_KEYS


def test_every_input_reaches_the_gamepad():
    maps = KeyMaps()
    maps.assign(1, "guide", "KeyG")
    for name, key in maps.maps[1].items():
        assert not maps.gamepad(1, {key}).at_rest(), name


def test_key_maps_are_saved(tmp_path):
    path = tmp_path / "new folder" / "keyboard.json"
    maps = KeyMaps(path)
    maps.assign(2, "a", "Semicolon", "ñ")
    maps.clear(2, "b")
    maps.save()
    again = KeyMaps(path)
    assert again.maps == maps.maps and "b" not in again.maps[2]
    assert again.label("Semicolon") == "Ñ"


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"gamepads": {"1": {}}}',
        '{"gamepads": {"1": {"a": 5}, "2": {}}}',
        '{"gamepads": {"1": {"a": "Escape"}, "2": {}}}',
        '{"gamepads": {"1": {"a": "KeyP", "b": "KeyP"}, "2": {}}}',
        '{"gamepads": {"1": {"rocket": "KeyP"}, "2": {}}}',
    ],
)
def test_damaged_key_maps_are_replaced_by_the_defaults(tmp_path, content):
    path = tmp_path / "keyboard.json"
    path.write_text(content)
    assert KeyMaps(path).maps == {1: DEFAULT_KEYS, 2: DEFAULT_KEYS}


def test_failure_to_save_is_reported(pads, tmp_path):
    manager, _, _ = pads
    (tmp_path / "file").write_text("")
    manager.key_maps = KeyMaps(tmp_path / "file" / "keyboard.json")
    assert "could not be saved" in manager.assign_key(1, "a", "KeyP")
    assert manager.key_maps.maps[1]["a"] == "KeyP"


@pytest.mark.parametrize(
    ("key", "label"),
    [("KeyW", "W"), ("Digit1", "1"), ("Numpad8", "Numpad 8"), ("PageUp", "Page Up"), ("F5", "F5"), ("ArrowUp", "↑")],
)
def test_key_labels(key, label):
    assert KeyMaps().label(key) == label


# Hardware configuration


def test_editing_keeps_unknown_elements():
    root = hw.parse(COMPETITION_CONFIG)
    hub = hw.element_at(root, "0/0")
    hw.ET.SubElement(hub, "FutureDevice", {"name": "mystery", "port": "9"})
    hw.set_device(hub, "MOTOR", 0, None, "RevRoboticsCoreHexMotor", " arm ", TYPES)
    hw.set_device(hub, "MOTOR", 3, None, None, None, TYPES)
    hw.set_device(hub, "I2C", 1, 2, "RevColorSensorV3", "color", TYPES)
    hw.validate(root)

    hub = hw.element_at(hw.parse(hw.serialize(root)), "0/0")
    assert hub.find("FutureDevice").get("name") == "mystery"
    assert hw.find_device(hub, "MOTOR", 0, None, TYPES).attrib == {"name": "arm", "port": "0"}
    assert hw.find_device(hub, "MOTOR", 3, None, TYPES) is None
    assert hw.find_device(hub, "I2C", 1, 2, TYPES).get("name") == "color"
    assert hw.find_device(hub, "I2C", 0, 1, TYPES).get("name") == "odometry"
    assert hw.find_device(hub, "SERVO", 0, None, TYPES).get("name") == "claw"


@pytest.mark.parametrize("name", ["", "a;b", "a&b", 'a"b', "a<b"])
def test_names_the_robot_cannot_store_are_refused(name):
    root = hw.parse(COMPETITION_CONFIG)
    hw.set_device(hw.element_at(root, "0/0"), "MOTOR", 0, None, "RevRoboticsCoreHexMotor", name, TYPES)
    with pytest.raises(hw.ConfigError):
        hw.validate(root)


@pytest.mark.parametrize("xml", ["", "nope", "<Other/>", "<!DOCTYPE x><Robot/>"])
def test_files_that_are_not_configurations_are_refused(xml):
    with pytest.raises(hw.ConfigError):
        hw.parse(xml)


def test_scanning_a_control_hub():
    root = hw.new_config()
    portal = hw.add_usb_device(root, "(embedded)", "LYNX_USB_DEVICE")
    modules = [
        {"imuType": "BHI260", "moduleAddress": 173, "revProductNumber": hw.EXPANSION_HUB_PRODUCT_NUMBER, "isParent": True},
        {"imuType": "none", "moduleAddress": 2, "revProductNumber": hw.EXPANSION_HUB_PRODUCT_NUMBER, "isParent": False},
        {"imuType": "none", "moduleAddress": 3, "revProductNumber": hw.SERVO_HUB_PRODUCT_NUMBER, "isParent": False},
    ]
    hw.add_modules(portal, modules)
    hw.add_modules(portal, modules)  # scanning again adds nothing
    assert hw.add_usb_device(root, "(embedded)", "LYNX_USB_DEVICE") is portal
    assert [(hub.tag, hub.get("name"), hub.get("port")) for hub in portal] == [
        ("LynxModule", "Control Hub", "173"),
        ("LynxModule", "Expansion Hub 2", "2"),
        ("ServoHub", "Servo Hub 3", "3"),
    ]
    assert portal.get("parentModuleAddress") == "173"
    assert portal[0][0].tag == "ControlHubImuBHI260AP"
    camera = hw.add_usb_device(root, "SN1", "WEBCAM")
    assert camera.get("name") == "Webcam 1"
    assert hw.add_usb_device(root, "SN2", "UNKNOWN_DEVICE") is None
    ethernet = hw.add_usb_device(root, "EthernetOverUsb:eth0:172.29.0.28", "ETHERNET_DEVICE")
    assert ethernet.get("ipAddress") == "172.29.0.1"
    hw.validate(root)
