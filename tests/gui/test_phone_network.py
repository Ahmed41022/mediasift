"""Which addresses the Phone page offers, and in which order. Plain data: no real adapter."""

from __future__ import annotations

from mediasift.gui.phone import network
from mediasift.gui.phone.network import Address, Interface, choose


def adapter(
    label: str,
    *addresses: str,
    kind: str = "ethernet",
    name: str = "eth",
    up: bool = True,
    running: bool = True,
    loopback: bool = False,
    hardware: str = "aa:bb:cc:00:11:22",
) -> Interface:
    return Interface(name, label, up, running, loopback, kind, hardware, addresses)


def test_only_private_ipv4_of_adapters_that_work_is_offered() -> None:
    found = choose(
        [
            adapter("public", "8.8.8.8", "172.32.0.1", "100.64.0.1", "192.0.2.1"),
            adapter("v6", "fe80::1", "fd00::2", "::1"),
            adapter("down", "192.168.1.2", up=False),
            adapter("unplugged", "192.168.1.3", running=False),
            adapter("loop", "127.0.0.1", loopback=True),
            adapter("marked loopback", "192.168.1.4", loopback=True),
            adapter("odd", "not an address", "0.0.0.0"),
            adapter("good", "10.1.2.3", "172.16.0.9", "172.31.255.1", "192.168.0.4"),
        ]
    )
    assert sorted(a.ip for a in found) == ["10.1.2.3", "172.16.0.9", "172.31.255.1", "192.168.0.4"]
    assert {a.name for a in found} == {"good"}


def test_wifi_cable_and_hotspot_come_first_and_virtual_adapters_last() -> None:
    found = choose(
        [
            adapter("vEthernet (WSL (Hyper-V firewall))", "172.20.0.1"),
            adapter("Ethernet 2", "192.168.56.1"),  # VirtualBox's own range
            adapter("Ethernet 3", "192.168.99.1", hardware="00:50:56:c0:00:08"),
            adapter("Work VPN", "10.8.0.2", kind="other"),
            adapter("tun0", "10.9.0.2", name="tun0", kind="other"),
            adapter("Box", "10.9.0.3", kind="virtual"),
            adapter("Cable left alone", "169.254.7.7"),
            adapter("Local Area Connection* 10", "192.168.137.1", kind="wifi"),
            adapter("Ethernet", "192.168.1.30"),
            adapter("Wi-Fi", "192.168.1.20", kind="wifi"),
            adapter("Bluetooth", "192.168.44.1", kind="other"),
        ]
    )
    assert [(a.name, a.kind) for a in found[:4]] == [
        ("Wi-Fi", network.WIFI),
        ("Ethernet", network.CABLE),
        ("Local Area Connection* 10", network.HOTSPOT),
        ("Bluetooth", network.OTHER),
    ]
    assert found[4].name == "Cable left alone"  # an address it gave itself: unlikely wanted
    assert {a.kind for a in found[5:]} == {network.VIRTUAL} and len(found) == 11


def test_a_word_that_only_contains_a_virtual_name_is_not_virtual() -> None:
    [found] = choose([adapter("Fortune network", "192.168.1.2")])
    assert found.kind == network.CABLE


def test_an_address_of_two_adapters_is_offered_once() -> None:
    found = choose([adapter("a", "192.168.1.2"), adapter("b", "192.168.1.2")])
    assert found == [Address("192.168.1.2", "a", network.CABLE)]


def test_the_adapters_of_this_computer_can_be_read() -> None:
    """Only that Qt's answers fit: which adapters there are is the machine's business."""
    for found in network.interfaces():
        assert isinstance(found.label, str) and isinstance(found.up, bool)
    for offered in network.addresses():
        assert not offered.ip.startswith("127.")
