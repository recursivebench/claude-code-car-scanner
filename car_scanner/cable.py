"""Find the OBD cable's serial port on macOS, Windows or Linux. Pure functions over pyserial's list.

A USB OBD-II cable is a USB-to-serial chip in front of an ELM327-compatible adapter. The common
chips and their USB vendor IDs: FTDI (0403; the Vgate vLinker FS in the video, OBDLink cables),
WCH CH340/CH341 (1A86; most low-cost ELM327 cables), Silicon Labs CP210x (10C4) and Prolific
PL2303 (067B). The cable shows up as:

* macOS: ``/dev/cu.usbserial*`` or ``/dev/cu.wchusbserial<n>`` (the call-out device,
  the one to open; its ``/dev/tty.`` twin is the same cable, not a second one);
* Windows: a ``COM`` port;
* Linux: ``/dev/ttyUSB<n>`` (or ``/dev/ttyACM<n>``).

The rule: exactly one port whose USB vendor ID is one of those chips. Anything else (none, or
several) asks the person to pass ``--port``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

USB_SERIAL_CHIPS: dict[int, str] = {
    0x0403: "FTDI",
    0x1A86: "WCH CH340/CH341",
    0x10C4: "Silicon Labs CP210x",
    0x067B: "Prolific PL2303",
}


class PortLike(Protocol):
    """The parts of pyserial's ListPortInfo used here."""

    device: str
    description: str
    vid: int | None


class CableNotFound(RuntimeError):
    """No single cable port: the message says what was found and what to do."""


def _twin_of_cu(device: str, devices: set[str]) -> bool:
    """True for /dev/tty.X when /dev/cu.X is also listed (the same cable, macOS)."""
    return device.startswith("/dev/tty.") and "/dev/cu." + device[len("/dev/tty.") :] in devices


def cable_ports(ports: Sequence[PortLike]) -> list[str]:
    """The likely OBD cables' device names, one per cable (macOS: the cu. device)."""
    devices = {p.device for p in ports}
    return [
        p.device for p in ports if p.vid in USB_SERIAL_CHIPS and not _twin_of_cu(p.device, devices)
    ]


def _how_it_shows(platform: str) -> str:
    if platform == "darwin":
        return "on a Mac it shows as /dev/cu.usbserial* or /dev/cu.wchusbserial..."
    if platform == "win32":
        return "on Windows it shows as a COM port in Device Manager"
    return "on Linux it shows as /dev/ttyUSB0"


def not_found_text(platform: str) -> str:
    """What to say when no cable is plugged in."""
    return (
        "No OBD cable found: no USB serial port from an FTDI, CH340, CP210x or PL2303 chip "
        f"({_how_it_shows(platform)}). Plug the cable into the laptop, then run "
        "`uv run scan.py ports` to see what is there, and pass --port if it is listed."
    )


def pick_port(ports: Sequence[PortLike], platform: str) -> str:
    """The one cable port's device name.

    Args:
        ports: pyserial's port list (``serial.tools.list_ports.comports()``).
        platform: ``sys.platform``.

    Returns:
        The device to open, e.g. ``COM3``, ``/dev/ttyUSB0`` or ``/dev/cu.usbserial*``.

    Raises:
        CableNotFound: none or more than one cable port; the message says which and what to do.
    """
    found = cable_ports(ports)
    if len(found) == 1:
        return found[0]
    seen = ", ".join(f"{p.device} ({p.description})" for p in ports) or "none"
    if not found:
        raise CableNotFound(f"{not_found_text(platform)} Ports seen: {seen}.")
    raise CableNotFound(
        f"More than one USB serial port ({', '.join(found)}): pass --port with the cable's one. "
        f"Ports seen: {seen}."
    )


def port_lines(ports: Sequence[PortLike]) -> list[str]:
    """One line per USB serial port for `scan.py ports`, the likely cables marked."""
    cable = set(cable_ports(ports))
    lines = [
        f"{p.device:<34} {p.description}"
        + (f"  <- likely the OBD cable ({USB_SERIAL_CHIPS[p.vid]})" if p.device in cable else "")
        for p in ports
        if p.vid is not None
    ]
    return lines or ["No USB serial ports found (built-in and Bluetooth ports are not listed)."]
