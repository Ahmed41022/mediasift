"""The peak memory of this process, as the operating system counts it."""

from __future__ import annotations

import sys
import tracemalloc
from pathlib import Path


def _windows_peak() -> int | None:
    """Peak working set of this process, from the Windows API."""
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined,unused-ignore]
    psapi = ctypes.windll.psapi  # type: ignore[attr-defined,unused-ignore]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    ok = psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return int(counters.PeakWorkingSetSize) if ok else None


def _linux_peak() -> int | None:
    """Peak resident memory since this program was started, from the kernel.

    Not ``ru_maxrss``: a process begins with the peak of the one that started it, so every
    step of a benchmark would report the memory that making the library took.
    """
    for line in Path("/proc/self/status").read_text(encoding="ascii", errors="replace").split("\n"):
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) * 1024
    return None


def _posix_peak() -> int | None:
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports KiB, macOS bytes.
    return int(peak) if sys.platform == "darwin" else int(peak) * 1024


def _native_peak() -> int | None:
    try:
        if sys.platform == "win32":
            return _windows_peak()
        if sys.platform == "linux":
            return _linux_peak()
        return _posix_peak()
    except (ImportError, OSError, AttributeError):
        return None


class MemoryProbe:
    """Peak memory in bytes, from the operating system or else from tracemalloc."""

    def __init__(self) -> None:
        self.method = "os-peak-rss"
        if _native_peak() is None:
            self.method = "tracemalloc"
            tracemalloc.start()

    def peak(self) -> int:
        if self.method == "tracemalloc":
            return tracemalloc.get_traced_memory()[1]
        return _native_peak() or 0
