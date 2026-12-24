"""The addresses at which a phone in the same network could reach this PC.

The adapters are read through Qt (``interfaces``); ``choose`` decides on plain data which
addresses are offered and in which order, so it is tested without a real adapter.

Only private IPv4 addresses are offered (RFC 1918, or link-local), never loopback: a phone
cannot reach it. Virtual adapters (WSL, Hyper-V, VirtualBox, VPNs) come last: a phone is
almost never in such a network, but it is not hidden, as the guess can be wrong.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

WIFI = "wifi"
CABLE = "cable"
HOTSPOT = "hotspot"
OTHER = "other"
VIRTUAL = "virtual"

_PRIVATE = tuple(
    ipaddress.IPv4Network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
)
# The addresses a PC takes when it is the hotspot: Windows, then NetworkManager on Linux.
_HOTSPOTS = tuple(ipaddress.IPv4Network(n) for n in ("192.168.137.0/24", "10.42.0.0/24"))
_VIRTUALBOX = ipaddress.IPv4Network("192.168.56.0/24")  # its host-only network by default
_VIRTUAL_NAMES = (
    "vethernet",
    "wsl",
    "hyper-v",
    "virtualbox",
    "vmware",
    "vmnet",
    "docker",
    "br-",
    "veth",
    "virbr",
    "vboxnet",
    "tailscale",
    "zerotier",
    "wireguard",
    "vpn",
    "utun",
    "tun",
    "tap",
    "wg",
    "zt",
)
# The first three bytes of the hardware address of virtual adapters.
_VIRTUAL_MAKERS = ("00:15:5d", "08:00:27", "0a:00:27", "00:50:56", "00:0c:29")


@dataclass(frozen=True, slots=True)
class Interface:
    """An adapter as the system tells it."""

    name: str  # the system's own, such as "eth0" or "ethernet_32769"
    label: str  # what a person knows it by, such as "Wi-Fi"
    up: bool
    running: bool
    loopback: bool
    kind: str  # "wifi", "ethernet", "virtual" or anything else
    hardware: str  # "aa:bb:cc:dd:ee:ff", or empty
    addresses: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Address:
    """An address a phone could use, with the adapter it belongs to."""

    ip: str
    name: str
    kind: str  # WIFI, CABLE, HOTSPOT, OTHER or VIRTUAL


def _starts(name: str, prefix: str) -> bool:
    """Whether a word of ``name`` begins with ``prefix`` ("tun0", but not "Fortune")."""
    words = name.replace("(", " ").replace(")", " ").replace("_", " ").split()
    return any(word.startswith(prefix) for word in words)


def _is_virtual(adapter: Interface, ip: ipaddress.IPv4Address) -> bool:
    if adapter.kind == VIRTUAL or ip in _VIRTUALBOX:
        return True
    if adapter.hardware.lower().startswith(_VIRTUAL_MAKERS):
        return True
    return any(
        _starts(text.lower(), prefix)
        for text in (adapter.name, adapter.label)
        for prefix in _VIRTUAL_NAMES
    )


def _kind_of(adapter: Interface, ip: ipaddress.IPv4Address) -> str:
    if any(ip in network for network in _HOTSPOTS):
        return HOTSPOT  # before the guess of "virtual": Windows names it like one
    if _is_virtual(adapter, ip):
        return VIRTUAL
    return {"wifi": WIFI, "ethernet": CABLE}.get(adapter.kind, OTHER)


def _order(address: Address) -> tuple[bool, int, str, str]:
    ip = ipaddress.IPv4Address(address.ip)
    first = (WIFI, CABLE, HOTSPOT, OTHER, VIRTUAL).index(address.kind)
    return (address.kind == VIRTUAL or ip.is_link_local), first, address.name, address.ip


def choose(adapters: Iterable[Interface]) -> list[Address]:
    """The addresses to offer, the one most likely wanted first."""
    found: dict[str, Address] = {}
    for adapter in adapters:
        if not (adapter.up and adapter.running) or adapter.loopback:
            continue
        for text in adapter.addresses:
            try:
                ip = ipaddress.IPv4Address(text)
            except ValueError:
                continue  # IPv6 is not offered
            if any(ip in network for network in _PRIVATE):
                kind = _kind_of(adapter, ip)
                found.setdefault(text, Address(text, adapter.label or adapter.name, kind))
    return sorted(found.values(), key=_order)


def interfaces() -> list[Interface]:
    """The adapters of this PC, as Qt sees them. Nothing is sent anywhere."""
    flag = QNetworkInterface.InterfaceFlag
    kinds = {
        QNetworkInterface.InterfaceType.Wifi: "wifi",
        QNetworkInterface.InterfaceType.Ethernet: "ethernet",
        QNetworkInterface.InterfaceType.Virtual: VIRTUAL,
    }
    ipv4 = QAbstractSocket.NetworkLayerProtocol.IPv4Protocol
    found = []
    for adapter in QNetworkInterface.allInterfaces():
        flags = adapter.flags()
        found.append(
            Interface(
                name=adapter.name(),
                label=adapter.humanReadableName(),
                up=bool(flags & flag.IsUp),
                running=bool(flags & flag.IsRunning),
                loopback=bool(flags & flag.IsLoopBack),
                kind=kinds.get(adapter.type(), OTHER),
                hardware=adapter.hardwareAddress(),
                addresses=tuple(
                    entry.ip().toString()
                    for entry in adapter.addressEntries()
                    if entry.ip().protocol() == ipv4
                ),
            )
        )
    return found


def addresses() -> list[Address]:
    """The addresses of this PC to offer now."""
    return choose(interfaces())
