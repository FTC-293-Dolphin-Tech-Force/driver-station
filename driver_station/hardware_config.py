"""Robot configuration files: parsing, editing, validating and merging in scanned hardware.

A configuration is kept as its XML tree, so elements this editor does not know about survive
an edit unchanged.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

EXPANSION_HUB_PRODUCT_NUMBER = 0x311152
SERVO_HUB_PRODUCT_NUMBER = 0x111855
CONTROL_HUB_ADDRESS = 173
EMBEDDED_SERIAL_NUMBER = "(embedded)"

LYNX_USB_DEVICE = "LynxUsbDevice"
LYNX_MODULE = "LynxModule"
SERVO_HUB = "ServoHub"
WEBCAM = "Webcam"
ETHERNET_DEVICE = "EthernetDevice"
TOP_LEVEL_TAGS = {LYNX_USB_DEVICE, WEBCAM, ETHERNET_DEVICE}

I2C = "I2C"
IMU_TAGS = {"BNO055": "LynxEmbeddedIMU", "BHI260": "ControlHubImuBHI260AP"}

# The robot cuts a saved file at the first ";", and XML writes each of these as an entity like "&amp;".
_UNSAFE = re.compile(r"[;&<>\"'\r\n\t]")


class ConfigError(ValueError):
    """The configuration is not valid. The message is shown to the user."""


@dataclass(frozen=True)
class PortGroup:
    title: str
    flavor: str
    ports: int


HUB_PORTS = {
    LYNX_MODULE: [
        PortGroup("Motors", "MOTOR", 4),
        PortGroup("Servos", "SERVO", 6),
        PortGroup("Digital devices", "DIGITAL_IO", 8),
        PortGroup("Analog inputs", "ANALOG_SENSOR", 4),
    ],
    SERVO_HUB: [PortGroup("Servos", "SERVO", 6)],
}
I2C_BUSES = 4


def new_config() -> ET.Element:
    return ET.Element("Robot", {"type": "FirstInspires-FTC"})


def parse(xml: str) -> ET.Element:
    if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise ConfigError("Not a robot configuration file.")
    try:
        root = ET.fromstring(xml.strip().encode())
    except ET.ParseError as error:
        raise ConfigError(f"The configuration is not valid XML: {error}.") from error
    if root.tag != "Robot":
        raise ConfigError("Not a robot configuration file.")
    return root


def serialize(root: ET.Element) -> str:
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def element_at(root: ET.Element, path: str) -> ET.Element:
    """Find an element from its child indexes, such as "0/1"."""
    element = root
    for index in path.split("/"):
        element = element[int(index)]
    return element


def remove_at(root: ET.Element, path: str) -> ET.Element:
    """Remove the element that `element_at` finds, and return it."""
    parent_path, _, index = path.rpartition("/")
    parent = element_at(root, parent_path) if parent_path else root
    element = parent[int(index)]
    parent.remove(element)
    return element


def port_of(element: ET.Element) -> int:
    try:
        return int(element.get("port", "-1"))
    except ValueError:
        return -1


def devices_of(hub: ET.Element, flavor: str, device_types: dict[str, dict[str, Any]]) -> Iterator[ET.Element]:
    for child in hub:
        if device_types.get(child.tag, {}).get("flavor") == flavor:
            yield child


def find_device(
    hub: ET.Element, flavor: str, port: int, bus: int | None, device_types: dict[str, dict[str, Any]]
) -> ET.Element | None:
    for device in devices_of(hub, flavor, device_types):
        if port_of(device) == port and (bus is None or device.get("bus", "0") == str(bus)):
            return device
    return None


def set_device(
    hub: ET.Element,
    flavor: str,
    port: int,
    bus: int | None,
    tag: str | None,
    name: str | None,
    device_types: dict[str, dict[str, Any]],
) -> None:
    """Put a device on a port, or clear the port when `tag` is empty."""
    device = find_device(hub, flavor, port, bus, device_types)
    if not tag:
        if device is not None:
            hub.remove(device)
        return
    if device is None:
        attributes = {"name": "", "port": str(port)}
        if bus is not None:
            attributes["bus"] = str(bus)
        device = ET.SubElement(hub, tag, attributes)
    device.tag = tag
    device.set("name", (name or "").strip())


def validate(root: ET.Element) -> None:
    """Raise ConfigError unless the robot can store and use this configuration."""
    if not len(root):
        raise ConfigError("The configuration has no devices.")
    for device in root:
        if device.tag not in TOP_LEVEL_TAGS:
            raise ConfigError(f"Unexpected device type {device.tag}.")
        if not device.get("serialNumber"):
            raise ConfigError(f"{device.get('name') or device.tag} has no serial number.")
        for hub in device:
            if port_of(hub) < 0:
                raise ConfigError(f"{hub.get('name') or hub.tag} has no address.")
            for child in hub:
                where = f"{hub.get('name')}, port {child.get('port', '?')}"
                if not child.get("name"):
                    raise ConfigError(f"The {child.tag} on {where} needs a name.")
                if port_of(child) < 0:
                    raise ConfigError(f"{child.get('name')} on {hub.get('name')} has no port.")
    for element in root.iter():
        if element is not root and not element.get("name"):
            raise ConfigError(f"A {element.tag} has no name.")
        for value in element.attrib.values():
            if match := _UNSAFE.search(value):
                raise ConfigError(f"“{value}” contains {match[0]!r}, which the robot cannot store.")


def validate_name(name: str) -> str:
    """Check a configuration's file name and return it cleaned up."""
    name = name.strip()
    if not name:
        raise ConfigError("Enter a name for the configuration.")
    if _UNSAFE.search(name) or re.search(r"[/\\:*?|]", name):
        raise ConfigError("The configuration name contains a character the robot cannot store.")
    return name


def unique_name(taken: set[str], preferred: str | None, pattern: str, number: int = 1) -> str:
    """Pick `preferred`, or the pattern with the first free number."""
    if preferred and preferred not in taken:
        return preferred
    if (name := pattern.format(number)) not in taken:
        return name
    number = 1
    while (name := pattern.format(number)) in taken:
        number += 1
    return name


def add_usb_device(root: ET.Element, serial_number: str, kind: str) -> ET.Element | None:
    """Add a scanned USB device unless it is already present. Returns its element."""
    for device in root:
        if device.get("serialNumber") == serial_number:
            return device

    taken = {device.get("name", "") for device in root}
    if kind == "LYNX_USB_DEVICE":
        preferred = "Control Hub Portal" if serial_number == EMBEDDED_SERIAL_NUMBER else None
        name = unique_name(taken, preferred, "Expansion Hub Portal {}")
        return ET.SubElement(root, LYNX_USB_DEVICE, {"name": name, "serialNumber": serial_number})
    if kind == "WEBCAM":
        return ET.SubElement(root, WEBCAM, {"name": unique_name(taken, None, "Webcam {}"), "serialNumber": serial_number})
    if kind == "ETHERNET_DEVICE":
        name = unique_name(taken, "Ethernet Device", "Ethernet Device {}")
        attributes = {"name": name, "serialNumber": serial_number, "ipAddress": default_ip_address(serial_number)}
        return ET.SubElement(root, ETHERNET_DEVICE, attributes)
    return None


def add_modules(usb_device: ET.Element, modules: list[dict[str, Any]]) -> None:
    """Add the hubs found behind a USB device unless they are already present."""
    for module in modules:
        address = module["moduleAddress"]
        product = module.get("revProductNumber")
        if module.get("isParent") and product == EXPANSION_HUB_PRODUCT_NUMBER:
            usb_device.set("parentModuleAddress", str(address))
        if any(port_of(hub) == address for hub in usb_device):
            continue

        taken = {hub.get("name", "") for hub in usb_device}
        if product == EXPANSION_HUB_PRODUCT_NUMBER:
            embedded = usb_device.get("serialNumber") == EMBEDDED_SERIAL_NUMBER
            is_control_hub = embedded and module.get("isParent") and address == CONTROL_HUB_ADDRESS
            name = unique_name(taken, "Control Hub" if is_control_hub else None, "Expansion Hub {}", address)
            hub = ET.SubElement(usb_device, LYNX_MODULE, {"name": name, "port": str(address)})
            if imu := IMU_TAGS.get(module.get("imuType", "")):
                ET.SubElement(hub, imu, {"name": "imu", "port": "0", "bus": "0"})
        elif product == SERVO_HUB_PRODUCT_NUMBER:
            name = unique_name(taken, None, "Servo Hub {}", address)
            ET.SubElement(usb_device, SERVO_HUB, {"name": name, "port": str(address)})


def default_ip_address(serial_number: str) -> str:
    """An Ethernet device's serial number holds our address on its network. The device is usually .1."""
    parts = serial_number.split(":")
    octets = parts[2].split(".") if len(parts) > 2 else []
    return ".".join([*octets[:3], "1"]) if len(octets) == 4 else "127.0.0.1"
