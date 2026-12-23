"""What a folder is stored on: an SSD, a hard disk or a network folder.

A hard disk has one head: several readers at a time make it jump between their files and are
slower than one. An SSD wants many readers, and a network folder a few. The system is asked,
and only asked: nothing is written, no file is opened for reading, no rights are needed.

The answer is a hint that decides how many files are read at a time, never what is done with
them. So whatever goes wrong the answer is ``unknown``, never an error, and a drive that does
not answer is not waited for longer than a moment.

``unknown`` is also the answer where the system is known to lie: drives behind USB (whose
adapters say anything or nothing) and the disks of virtual machines. macOS is not asked yet.
"""

from __future__ import annotations

import logging
import ntpath
import os
import re
import stat
import struct
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from mediasift.core.paths import StrPath, fs_path, plain_path
from mediasift.core.types import FileSignature

log = logging.getLogger(__name__)

AUTO = "auto"
PROFILES = (AUTO, "ssd", "hdd", "network")

TIME_LIMIT = 2.0
"""Seconds to wait for one answer. A disk that sleeps, or a dead connection, takes longer."""


class StorageKind(StrEnum):
    """What a folder is on."""

    SSD = "ssd"
    HDD = "hdd"
    NETWORK = "network"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Disk:
    """Where a folder is. Folders on one disk (or one share) have equal ``name``."""

    kind: StorageKind = StorageKind.UNKNOWN
    name: str = ""


class Probe(Protocol):
    """Asks one system."""

    def disk_of(self, folder: str) -> Disk:
        """The disk of an absolute path without links. May raise OSError."""
        ...


_profile = AUTO


def configure(profile: str = AUTO) -> None:
    """Treat every folder as this kind from now on (the ``[jobs] profile`` setting)."""
    global _profile
    if profile not in PROFILES:
        raise ValueError(f"unknown profile: {profile}")
    _profile = profile


class StoredFile(Protocol):
    """A file whose signature is known, such as a ``FileRecord``."""

    @property
    def path(self) -> Path: ...

    @property
    def signature(self) -> FileSignature: ...


class Disks:
    """Finds the disks of folders and files for one run, and remembers them. For one thread.

    Make a new one for each run: drives come and go while the window is open.
    """

    def __init__(
        self,
        profile: str | None = None,
        probe: Probe | None = None,
        time_limit: float = TIME_LIMIT,
    ) -> None:
        self._profile = _profile if profile is None else profile
        self._probe = probe if probe is not None else _system_probe()
        self._limit = time_limit
        self._folders: dict[str, Disk] = {}
        self._volumes: dict[tuple[str, int], Disk] = {}
        self._slow: dict[str, Disk] = {}

    @property
    def tells_apart(self) -> bool:
        """False when every disk is treated alike, as an SSD: then there is nothing to ask."""
        return self._profile != StorageKind.SSD

    def of(self, folder: StrPath) -> Disk:
        """The disk of a folder. Never raises.

        With a profile other than "auto" the kind is the profile's, and only the name is found
        out: two hard disks are still read at the same time.
        """
        if not self.tells_apart:
            return Disk(StorageKind.SSD)
        text = os.fspath(folder)
        if text not in self._folders:
            found = self._ask(text)
            if self._profile != AUTO:
                found = Disk(StorageKind(self._profile), found.name)
            self._folders[text] = found
        return self._folders[text]

    def of_file(self, file: StoredFile) -> Disk:
        """The disk of a file. Asked once for each volume, which its signature tells: asking
        for every folder of a large library would take a second or more."""
        volume = file.path.anchor, file.signature.dev
        found = self._volumes.get(volume)
        if found is None:
            found = self._volumes[volume] = self.of(file.path.parent)
        return found

    def _ask(self, folder: str) -> Disk:
        drive = ntpath.splitdrive(plain_path(folder))[0].casefold()
        if drive in self._slow:
            return self._slow[drive]
        found = self._ask_in_time(folder)
        if found is None:
            # Opening a folder can wake a sleeping disk; its drive may answer without that.
            log.debug("the drive of %r does not answer", folder)
            root = self._ask_in_time(drive + os.sep) if drive else None
            found = self._slow[drive] = root or Disk()
        return found

    def _ask_in_time(self, folder: str) -> Disk | None:
        """The answer, or None when it takes too long. The thread is then left behind: nothing
        can interrupt a call that waits for a dead drive."""
        answers: list[Disk] = []
        thread = threading.Thread(
            target=lambda: answers.append(_answer(self._probe, folder)),
            name="mediasift-storage",
            daemon=True,
        )
        thread.start()
        thread.join(self._limit)
        return answers[0] if answers else None


def _answer(probe: Probe, folder: str) -> Disk:
    try:
        return probe.disk_of(folder)
    except Exception as exc:  # noqa: BLE001 - only a hint: the job must run without it
        log.debug("cannot tell what %r is on: %s", folder, exc)
        return Disk()


def _together(disks: Iterable[Disk]) -> Disk:
    """One answer for a volume that lies on several disks: that of its slowest."""
    parts = list(disks)
    kinds = {disk.kind for disk in parts}
    if StorageKind.HDD in kinds:
        kind = StorageKind.HDD
    elif kinds == {StorageKind.SSD}:
        kind = StorageKind.SSD
    else:
        kind = StorageKind.UNKNOWN
    return Disk(kind, min((disk.name for disk in parts if disk.kind is kind), default=""))


_VIRTUAL = re.compile("virtual|qemu|vbox|vmware", re.IGNORECASE)


class _NoProbe:
    """A system that is not asked."""

    def disk_of(self, folder: str) -> Disk:
        return Disk()


def _system_probe() -> Probe:
    if sys.platform == "win32":
        return WindowsProbe(WindowsCalls())
    if sys.platform == "linux":
        return LinuxProbe()
    return _NoProbe()


# --------------------------------------------------------------------------- Windows

_DRIVE_REMOTE = 4

_BUS_NVME = 17
# 1394, USB, virtual, file-backed virtual: adapters and hosts that hide the real disk.
_BUSES_THAT_HIDE = frozenset({4, 7, 14, 15})


@dataclass(frozen=True, slots=True)
class DiskFacts:
    """What Windows says about one physical disk. ``seeks`` is None when it does not know."""

    seeks: bool | None = None
    bus: int = 0
    product: str = ""

    def kind(self) -> StorageKind:
        if self.bus in _BUSES_THAT_HIDE or _VIRTUAL.search(self.product):
            return StorageKind.UNKNOWN
        if self.seeks is None:
            return StorageKind.SSD if self.bus == _BUS_NVME else StorageKind.UNKNOWN
        return StorageKind.HDD if self.seeks else StorageKind.SSD


class Calls(Protocol):
    """The questions put to Windows; a protocol, so that tests can answer them."""

    def drive_type(self, root: str) -> int: ...

    def final_path(self, folder: str, *, by_volume: bool) -> str: ...

    def disk_numbers(self, volume: str) -> list[int]: ...

    def disk_facts(self, number: int) -> DiskFacts: ...


class WindowsProbe:
    r"""Folder -> volume -> physical disks -> does reading there cost a seek?

    The volume comes from the opened folder, not from its drive letter: that sees through
    substituted drives, mounted folders and junctions.
    """

    _VOLUME = re.compile(r"\\\\\?\\Volume\{[^}]*\}", re.IGNORECASE)

    def __init__(self, calls: Calls) -> None:
        self._calls = calls
        self._volumes: dict[str, Disk] = {}

    def disk_of(self, folder: str) -> Disk:
        drive = ntpath.splitdrive(plain_path(folder))[0]
        if drive.startswith("\\\\"):
            return Disk(StorageKind.NETWORK, drive.casefold())
        # Known without asking the server, which may be dead.
        if self._calls.drive_type(drive + "\\") == _DRIVE_REMOTE:
            return Disk(StorageKind.NETWORK, drive.casefold())
        try:
            path = self._calls.final_path(folder, by_volume=True)
        except OSError:
            # A share has no volume: a junction or a substituted drive may lead to one.
            path = self._calls.final_path(folder, by_volume=False)
            if path[:8].upper() == "\\\\?\\UNC\\":
                share = ntpath.splitdrive("\\\\" + path[8:])[0]
                return Disk(StorageKind.NETWORK, share.casefold())
            return Disk()
        found = self._VOLUME.match(path)
        if found is None:
            return Disk()
        volume = found.group()
        if volume not in self._volumes:
            self._volumes[volume] = self._disk_of_volume(volume)
        return self._volumes[volume]

    def _disk_of_volume(self, volume: str) -> Disk:
        numbers = self._calls.disk_numbers(volume)
        return _together(
            Disk(self._calls.disk_facts(number).kind(), f"disk {number}") for number in numbers
        )


if sys.platform == "win32":
    import ctypes
    from collections.abc import Iterator
    from contextlib import contextmanager
    from ctypes import wintypes

    _SHARE_ALL = 7
    _OPEN_EXISTING = 3
    _BACKUP_SEMANTICS = 0x02000000  # needed to open a folder
    _INVALID_HANDLE = ctypes.c_void_p(-1).value

    _QUERY_PROPERTY = 0x002D1400  # IOCTL_STORAGE_QUERY_PROPERTY
    _DISK_EXTENTS = 0x00560000  # IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS
    _DEVICE_PROPERTY = 0
    _SEEK_PENALTY_PROPERTY = 7

    class WindowsCalls:
        """The real questions. Everything is opened without any access right, which needs no
        administrator and cannot read or change anything."""

        def __init__(self) -> None:
            dll = ctypes.WinDLL("kernel32", use_last_error=True)
            text, number, handle = wintypes.LPCWSTR, wintypes.DWORD, wintypes.HANDLE
            self._drive_type = dll.GetDriveTypeW
            self._drive_type.argtypes = [text]
            self._drive_type.restype = wintypes.UINT
            self._create = dll.CreateFileW
            self._create.argtypes = [text, number, number, ctypes.c_void_p, number, number, handle]
            self._create.restype = handle
            self._close = dll.CloseHandle
            self._close.argtypes = [handle]
            self._final = dll.GetFinalPathNameByHandleW
            self._final.argtypes = [handle, wintypes.LPWSTR, number, number]
            self._final.restype = number
            self._control = dll.DeviceIoControl
            self._control.argtypes = [
                *(handle, number, ctypes.c_void_p, number, ctypes.c_void_p, number),
                *(ctypes.POINTER(number), ctypes.c_void_p),
            ]
            self._control.restype = wintypes.BOOL

        def drive_type(self, root: str) -> int:
            return int(self._drive_type(root))

        def final_path(self, folder: str, *, by_volume: bool) -> str:
            with self._opened(fs_path(folder)) as handle:
                size = 1024
                while True:
                    buffer = ctypes.create_unicode_buffer(size)
                    length = int(self._final(handle, buffer, size, 1 if by_volume else 0))
                    if not length:
                        raise ctypes.WinError(ctypes.get_last_error())
                    if length < size:
                        return buffer.value
                    size = length + 1

        def disk_numbers(self, volume: str) -> list[int]:
            with self._opened(volume) as handle:
                answer = self._ask(handle, _DISK_EXTENTS, b"", 8 + 24 * 64)
            count = struct.unpack_from("<I", answer)[0]
            return [struct.unpack_from("<I", answer, 8 + 24 * i)[0] for i in range(count)]

        def disk_facts(self, number: int) -> DiskFacts:
            with self._opened(rf"\\.\PhysicalDrive{number}") as handle:
                device = self._property(handle, _DEVICE_PROPERTY)
                penalty = self._property(handle, _SEEK_PENALTY_PROPERTY)
            bus, product = 0, ""
            if len(device) >= 32:
                bus = struct.unpack_from("<I", device, 28)[0]
                start = struct.unpack_from("<I", device, 16)[0]
                if start:
                    product = device[start:].split(b"\0", 1)[0].decode("ascii", "replace")
            return DiskFacts(bool(penalty[8]) if len(penalty) > 8 else None, bus, product)

        def _property(self, handle: int, which: int) -> bytes:
            """A property of a disk, or nothing when its driver does not know it."""
            try:
                return self._ask(handle, _QUERY_PROPERTY, struct.pack("<III", which, 0, 0), 1024)
            except OSError:
                return b""

        def _ask(self, handle: int, code: int, question: bytes, size: int) -> bytes:
            answer = ctypes.create_string_buffer(size)
            length = wintypes.DWORD()
            if not self._control(
                handle, code, question, len(question), answer, size, ctypes.byref(length), None
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return answer.raw[: length.value]

        @contextmanager
        def _opened(self, name: str) -> Iterator[int]:
            handle = self._create(
                name, 0, _SHARE_ALL, None, _OPEN_EXISTING, _BACKUP_SEMANTICS, None
            )
            if handle is None or handle == _INVALID_HANDLE:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield handle
            finally:
                self._close(handle)


# --------------------------------------------------------------------------- Linux

_NETWORK_SYSTEMS = frozenset(
    {"nfs", "nfs4", "cifs", "smb3", "smbfs", "ncpfs", "afs", "ceph", "glusterfs", "lustre"}
    | {"davfs", "fuse.sshfs", "fuse.rclone", "fuse.s3fs", "fuse.davfs2", "fuse.glusterfs"}
    | {"fuse.curlftpfs", "fuse.smbnetfs", "fuse.gvfsd-fuse", "fuse.ceph", "fuse.cephfs"}
)
_MAX_DEPTH = 8  # an encrypted volume on LVM on RAID on partitions is four


@dataclass(frozen=True, slots=True)
class _Mount:
    folder: str
    device: str
    system: str
    source: str


class LinuxProbe:
    """Mount table -> block device -> the disks under it -> ``queue/rotational``.

    Only ``/proc``, ``/sys`` and ``/dev`` are looked at, never the folder: a dead network mount
    is recognised without touching it.
    """

    def __init__(self, sys_folder: Path = Path("/sys"), mounts: str | None = None) -> None:
        self._sys = sys_folder
        self._mounts = _parse_mounts(mounts if mounts is not None else _read_mounts())
        self._devices: dict[str, Disk] = {}

    def disk_of(self, folder: str) -> Disk:
        mount = self._mount_of(folder)
        if mount is None:
            return Disk()
        if mount.system in _NETWORK_SYSTEMS:
            return Disk(StorageKind.NETWORK, mount.source)
        if mount.device not in self._devices:
            self._devices[mount.device] = self._disk_of_mount(mount)
        return self._devices[mount.device]

    def _mount_of(self, folder: str) -> _Mount | None:
        found: _Mount | None = None
        for mount in self._mounts:
            inside = folder == mount.folder or folder.startswith(mount.folder.rstrip("/") + "/")
            # The last of equal ones: it covers the others.
            if inside and (found is None or len(mount.folder) >= len(found.folder)):
                found = mount
        return found

    def _disk_of_mount(self, mount: _Mount) -> Disk:
        entry = self._sys / "dev" / "block" / mount.device
        if not entry.exists():
            # Btrfs has a device number of its own and names one of its disks as the source.
            if sys.platform == "win32" or not mount.source.startswith("/dev/"):
                return Disk()
            st = os.stat(mount.source)  # noqa: PTH116
            if not stat.S_ISBLK(st.st_mode):
                return Disk()
            number = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
            entry = self._sys / "dev" / "block" / number
        return self._disk_of_device(entry.resolve(strict=True))

    def _disk_of_device(self, device: Path, depth: int = 0) -> Disk:
        if (device / "partition").exists():
            device = device.parent
        slaves = device / "slaves"
        below = sorted(slaves.iterdir()) if slaves.is_dir() else []
        if below and depth < _MAX_DEPTH:  # LVM, encryption, RAID
            return _together(self._disk_of_device(one.resolve(), depth + 1) for one in below)
        return Disk(self._kind_of_device(device), device.name)

    @staticmethod
    def _kind_of_device(device: Path) -> StorageKind:
        if any(re.fullmatch(r"usb\d+", part) for part in device.parts):
            return StorageKind.UNKNOWN
        if _text(device / "queue" / "rotational") == "0":
            return StorageKind.SSD
        # Loop devices and the disks of virtual machines say "rotational" whatever is below.
        model = _text(device / "device" / "vendor") + " " + _text(device / "device" / "model")
        hidden = "virtual" in device.parts or device.name.startswith(("vd", "xvd", "nbd"))
        if hidden or _VIRTUAL.search(model) or _text(device / "queue" / "rotational") != "1":
            return StorageKind.UNKNOWN
        return StorageKind.HDD


def _text(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_mounts() -> str:
    try:
        return os.fsdecode(Path("/proc/self/mountinfo").read_bytes())
    except OSError:
        return ""


def _parse_mounts(text: str) -> list[_Mount]:
    """Lines such as ``36 35 8:1 / /mnt/a rw shared:1 - ext4 /dev/sda1 rw`` (proc(5))."""
    found = []
    for line in text.split("\n"):
        left, dash, right = line.partition(" - ")
        fields, rest = left.split(" "), right.split(" ")
        if dash and len(fields) >= 5 and len(rest) >= 2:
            found.append(_Mount(_plain(fields[4]), fields[2], rest[0], _plain(rest[1])))
    return found


def _plain(field: str) -> str:
    r"""A field of the mount table: spaces, tabs, line ends and backslashes are ``\040``..."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)
