"""What a folder is on: with fake systems, and once with the real one."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.core import storage
from mediasift.core.storage import (
    Disk,
    DiskFacts,
    Disks,
    LinuxProbe,
    StorageKind,
    WindowsProbe,
)
from mediasift.core.types import FileRecord, FileSignature, MediaType

SSD, HDD = StorageKind.SSD, StorageKind.HDD
NETWORK, UNKNOWN = StorageKind.NETWORK, StorageKind.UNKNOWN

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="needs Linux names and links")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")


@pytest.fixture(autouse=True)
def usual_profile() -> Iterator[None]:
    storage.configure()
    yield
    storage.configure()


# --- the front --------------------------------------------------------------------------------


class Answers:
    """A probe that gives one answer and writes down what it was asked."""

    def __init__(self, answer: Disk | Exception) -> None:
        self.answer = answer
        self.asked: list[str] = []

    def disk_of(self, folder: str) -> Disk:
        self.asked.append(folder)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_this_computer_answers_quickly_and_without_an_error(tmp_path: Path) -> None:
    started = time.perf_counter()
    disk = Disks().of(tmp_path)
    assert time.perf_counter() - started < 1.5
    assert isinstance(disk.kind, StorageKind)
    assert Disks().of(tmp_path / "nothing" / "here").kind in StorageKind


def test_a_folder_is_asked_about_once() -> None:
    probe = Answers(Disk(HDD, "sda"))
    disks = Disks(probe=probe)
    assert disks.of("/a") == disks.of("/a") == Disk(HDD, "sda")
    assert probe.asked == ["/a"]


@pytest.mark.parametrize("error", [OSError("gone"), RuntimeError("a bug"), ValueError("NUL")])
def test_an_error_means_unknown(error: Exception) -> None:
    assert Disks(probe=Answers(error)).of("/a") == Disk()


def test_a_dead_drive_does_not_hang_and_is_not_waited_for_again() -> None:
    release = threading.Event()

    class Dead:
        def disk_of(self, folder: str) -> Disk:
            release.wait(20)
            return Disk(SSD, "late")

    disks = Disks(probe=Dead(), time_limit=0.1)
    started = time.perf_counter()
    try:
        assert disks.of("/dead/1") == Disk()
        assert disks.of("/dead/2") == Disk()
        assert time.perf_counter() - started < 2
    finally:
        release.set()


@windows_only
def test_the_drive_answers_for_a_folder_that_does_not() -> None:
    release = threading.Event()

    class Asleep:
        def disk_of(self, folder: str) -> Disk:
            if folder != "e:\\":
                release.wait(20)
            return Disk(HDD, "disk 3")

    try:
        assert Disks(probe=Asleep(), time_limit=0.2).of("E:\\Photos") == Disk(HDD, "disk 3")
    finally:
        release.set()


def test_a_profile_replaces_the_kind_but_not_the_disk() -> None:
    probe = Answers(Disk(UNKNOWN, "sda"))
    assert Disks("hdd", probe).of("/a") == Disk(HDD, "sda")
    assert Disks("network", probe).of("/a") == Disk(NETWORK, "sda")
    assert len(probe.asked) == 2
    assert Disks("ssd", probe).of("/a") == Disk(SSD)
    assert len(probe.asked) == 2  # nothing depends on the answer
    assert not Disks("ssd", probe).tells_apart


def test_the_configured_profile_is_the_default() -> None:
    probe = Answers(Disk(SSD, "sda"))
    storage.configure("hdd")
    assert Disks(probe=probe).of("/a").kind is HDD
    assert Disks("auto", probe).of("/a").kind is SSD
    with pytest.raises(ValueError, match="floppy"):
        storage.configure("floppy")


def record(path: Path, dev: int) -> FileRecord:
    return FileRecord(1, 1, path, Path(path.name), MediaType.IMAGE, FileSignature(1, 1, dev, 1))


def test_files_are_asked_about_once_for_each_volume() -> None:
    probe = Answers(Disk(HDD, "sda"))
    disks = Disks(probe=probe)
    top = Path("/photos").absolute()
    for number in range(50):
        assert disks.of_file(record(top / str(number) / "a.jpg", dev=number % 2)).kind is HDD
    assert probe.asked == [str(top / "0"), str(top / "1")]


# --- Windows ----------------------------------------------------------------------------------


class FakeWindows:
    """Drives C: (SSD), D: and E: (one hard disk), and what else a test adds."""

    def __init__(self) -> None:
        self.types = {"Z:\\": 4}
        self.volumes = {"C:": "0a", "D:": "0d", "E:": "0e"}
        self.numbers = {"0a": [0], "0d": [1], "0e": [1]}
        self.facts = {0: DiskFacts(False, 17), 1: DiskFacts(True, 11)}
        self.shares: dict[str, str] = {}
        self.questions: list[str] = []

    def drive_type(self, root: str) -> int:
        return self.types.get(root, 3)

    def final_path(self, folder: str, *, by_volume: bool) -> str:
        self.questions.append(folder)
        if folder in self.shares:
            if by_volume:
                raise OSError("a share has no volume")
            return self.shares[folder]
        for start in sorted(self.volumes, key=len, reverse=True):
            if folder.startswith(start):
                return "\\\\?\\Volume{" + self.volumes[start] + "}" + folder[len(start) :]
        raise FileNotFoundError(folder)

    def disk_numbers(self, volume: str) -> list[int]:
        return self.numbers[volume[volume.index("{") + 1 : -1]]

    def disk_facts(self, number: int) -> DiskFacts:
        self.questions.append(f"disk {number}")
        return self.facts[number]


@pytest.fixture
def windows() -> FakeWindows:
    return FakeWindows()


def ask(calls: FakeWindows, folder: str) -> Disk:
    return Disks("auto", WindowsProbe(calls)).of(folder)


def test_windows_ssd_and_hard_disk(windows: FakeWindows) -> None:
    assert ask(windows, "C:\\Photos") == Disk(SSD, "disk 0")
    assert ask(windows, "D:\\Photos") == Disk(HDD, "disk 1")
    assert ask(windows, "E:\\") == ask(windows, "D:\\Photos")  # two partitions, one head


@windows_only  # plain_path knows the prefix there only
def test_windows_long_paths(windows: FakeWindows) -> None:
    windows.volumes["\\\\?\\D:"] = "0d"
    assert ask(windows, "\\\\?\\D:\\Photos") == Disk(HDD, "disk 1")


def test_windows_shares_are_known_without_asking_them(windows: FakeWindows) -> None:
    share = Disk(NETWORK, "\\\\nas\\photos")
    assert ask(windows, "\\\\NAS\\Photos\\2024") == share
    assert ask(windows, "Z:\\2024") == Disk(NETWORK, "z:")
    assert windows.questions == []


@windows_only  # plain_path knows the prefix there only
def test_windows_shares_with_the_long_prefix(windows: FakeWindows) -> None:
    assert ask(windows, "\\\\?\\UNC\\NAS\\Photos\\2024") == Disk(NETWORK, "\\\\nas\\photos")


def test_windows_substituted_drives_and_mounted_folders(windows: FakeWindows) -> None:
    windows.volumes["S:"] = "0d"  # subst S: D:\Photos
    windows.volumes["C:\\mnt\\old"] = "0d"
    windows.shares["T:\\2024"] = "\\\\?\\UNC\\nas\\photos\\2024"  # subst T: \\nas\photos
    assert ask(windows, "S:\\2024") == Disk(HDD, "disk 1")
    assert ask(windows, "C:\\mnt\\old\\2024") == Disk(HDD, "disk 1")
    assert ask(windows, "C:\\mnt") == Disk(SSD, "disk 0")
    assert ask(windows, "T:\\2024") == Disk(NETWORK, "\\\\nas\\photos")


@pytest.mark.parametrize(
    ("facts", "disk"),
    [
        ({1: DiskFacts(False, 11), 2: DiskFacts(True, 11)}, Disk(HDD, "disk 2")),
        ({1: DiskFacts(False, 11), 2: DiskFacts(False, 11)}, Disk(SSD, "disk 1")),
        ({1: DiskFacts(False, 11), 2: DiskFacts(None, 11)}, Disk(UNKNOWN, "disk 2")),
    ],
)
def test_windows_volume_over_two_disks(
    windows: FakeWindows, facts: dict[int, DiskFacts], disk: Disk
) -> None:
    windows.numbers["0d"] = [2, 1]
    windows.facts = facts
    assert ask(windows, "D:\\Photos") == disk


@pytest.mark.parametrize(
    ("facts", "kind"),
    [
        (DiskFacts(None, 11), UNKNOWN),
        (DiskFacts(None, 17), SSD),  # NVMe
        (DiskFacts(True, 7), UNKNOWN),  # USB, whatever it says
        (DiskFacts(False, 7), UNKNOWN),
        (DiskFacts(True, 10, "Virtual Disk"), UNKNOWN),
        (DiskFacts(True, 11, "QEMU HARDDISK"), UNKNOWN),
        (DiskFacts(True, 11, "ST4000DM004"), HDD),
    ],
)
def test_what_windows_says_about_a_disk(facts: DiskFacts, kind: StorageKind) -> None:
    assert facts.kind() is kind


def test_windows_missing_folder(windows: FakeWindows) -> None:
    assert ask(windows, "Q:\\nothing") == Disk()


@windows_only
def test_the_real_windows_answers_without_rights(tmp_path: Path) -> None:
    calls = storage.WindowsCalls()
    path = calls.final_path(str(tmp_path), by_volume=True)
    assert path.startswith("\\\\?\\Volume{")
    assert calls.disk_numbers(path[: path.index("}") + 1])
    with pytest.raises(OSError, match="WinError"):
        calls.final_path(str(tmp_path / "nothing"), by_volume=True)


@windows_only
def test_a_junction_leads_to_the_same_disk(tmp_path: Path) -> None:
    import _winapi

    (tmp_path / "real").mkdir()
    _winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "link"))
    disks = Disks("auto")
    assert disks.of(tmp_path / "link") == disks.of(tmp_path / "real")


# --- Linux ------------------------------------------------------------------------------------

MOUNTS = r"""
22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw
23 22 0:5 / /dev rw - devtmpfs udev rw
30 22 8:17 / /mnt/old\040photos rw - ext4 /dev/sdb1 rw
31 22 0:50 / /mnt/nas rw - nfs4 nas:/photos rw
32 22 0:51 / /mnt/win rw - cifs //pc/share rw
33 22 0:52 / /mnt/ssh rw - fuse.sshfs me@host:/ rw
34 22 253:1 / /mnt/safe rw - xfs /dev/mapper/safe rw
35 22 8:33 / /media/stick rw - vfat /dev/sdc1 rw
36 22 252:1 / /mnt/vm rw - ext4 /dev/vda1 rw
37 22 9:0 / /mnt/raid rw - ext4 /dev/md0 rw
38 22 0:60 / /mnt/tank rw - zfs tank/photos rw
39 31 8:17 / /mnt/nas/covered rw - ext4 /dev/sdb1 rw
40 22 7:0 / /mnt/image rw - ext4 /dev/loop0 rw
broken line
"""


@pytest.fixture
def sys_folder(tmp_path: Path) -> Path:
    """A small ``/sys``: sda (SSD), sdb (hard disk), sdc (USB), vda, an encrypted volume on LVM
    on sdb, and a RAID of sda and sdb."""
    devices = tmp_path / "devices"
    block = tmp_path / "dev" / "block"
    block.mkdir(parents=True)

    def disk(place: str, number: str, rotational: str, *parts: str, model: str = "Disk") -> Path:
        folder = devices / place
        (folder / "queue").mkdir(parents=True)
        (folder / "queue" / "rotational").write_text(rotational + "\n")
        (folder / "slaves").mkdir()
        (folder / "device").mkdir()
        (folder / "device" / "model").write_text(model + "\n")
        os.symlink(folder, block / number)
        for index, part in enumerate(parts, 1):
            inner = folder / f"{folder.name}{index}"
            inner.mkdir()
            (inner / "partition").write_text(f"{index}\n")
            os.symlink(inner, block / part)
        return folder

    sda = disk("pci0/ata1/block/sda", "8:0", "0", "8:1", "8:2")
    sdb = disk("pci0/ata2/block/sdb", "8:16", "1", "8:17", "8:18")
    disk("pci0/usb2/2-1/block/sdc", "8:32", "1", "8:33")
    disk("pci0/virtio1/block/vda", "252:0", "1", "252:1")
    disk("virtual/block/loop0", "7:0", "1")
    lvm = disk("virtual/block/dm-0", "253:0", "1")
    os.symlink(sdb / "sdb2", lvm / "slaves" / "sdb2")
    safe = disk("virtual/block/dm-1", "253:1", "1")
    os.symlink(lvm, safe / "slaves" / "dm-0")
    raid = disk("virtual/block/md0", "9:0", "1")
    os.symlink(sda / "sda1", raid / "slaves" / "sda1")
    os.symlink(sdb / "sdb1", raid / "slaves" / "sdb1")
    return tmp_path


@linux_only
@pytest.mark.parametrize(
    ("folder", "disk"),
    [
        ("/home/me", Disk(SSD, "sda")),
        ("/mnt/old photos", Disk(HDD, "sdb")),
        ("/mnt/old photos/2024", Disk(HDD, "sdb")),
        ("/mnt/old photos 2", Disk(SSD, "sda")),
        ("/mnt/nas/a", Disk(NETWORK, "nas:/photos")),
        ("/mnt/win", Disk(NETWORK, "//pc/share")),
        ("/mnt/ssh/a", Disk(NETWORK, "me@host:/")),
        ("/mnt/nas/covered/a", Disk(HDD, "sdb")),
        ("/mnt/safe/a", Disk(HDD, "sdb")),
        ("/mnt/raid", Disk(HDD, "sdb")),
        ("/media/stick", Disk(UNKNOWN, "sdc")),
        ("/mnt/vm", Disk(UNKNOWN, "vda")),
        ("/mnt/image", Disk(UNKNOWN, "loop0")),
        ("/mnt/tank", Disk()),
        ("/dev", Disk()),
    ],
)
def test_linux(sys_folder: Path, folder: str, disk: Disk) -> None:
    assert Disks("auto", LinuxProbe(sys_folder, MOUNTS)).of(folder) == disk


def test_linux_network_mounts_need_no_look_at_the_folder(tmp_path: Path) -> None:
    probe = LinuxProbe(tmp_path / "no sys", MOUNTS)
    assert probe.disk_of("/mnt/nas/2024") == Disk(NETWORK, "nas:/photos")
    assert Disks("auto", probe).of("/home") == Disk()


def test_no_mount_table() -> None:
    assert LinuxProbe(Path("/nowhere"), "").disk_of("/home") == Disk()
