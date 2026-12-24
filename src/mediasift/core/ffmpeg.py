"""Running ffmpeg and ffprobe, the separate programs that decode video and audio.

They are separate programs on purpose: their licence depends on how they were built, so
MediaSift never links or bundles them. They are found by a setting (``[tools]``) or on PATH,
and a missing one disables video features with an explanation instead of failing.

Everything goes through one runner, built so that a file can never do harm:

* Arguments are a list, never a shell. Inputs are given as ``file:`` plus the absolute path,
  with a protocol and a container whitelist: a name such as ``-x.mp4``, ``concat:a|b.mp4``
  or ``http:...`` is only ever a local file, and a playlist (HLS, concat) or any container
  that points at other files or URLs is refused instead of followed.
* Every run has a time-out and may have a cancel check. Either one, an error, or a reader
  that stops early kills the process and waits for it: nothing is ever left running.
* Only the last few kilobytes of the tool's messages are kept, for error messages.
* Files are only read. The one exception, :func:`write_tagged_copy`, writes into an empty file
  the caller has just made, and refuses any other.

This module is in the core layer, so it uses the standard library only.
"""

from __future__ import annotations

import json
import math
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from array import array
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from mediasift.core.bundle import child_environment
from mediasift.core.errors import JobCancelled, ReaderError
from mediasift.core.paths import fs_path

PROBE_TIMEOUT = 30.0
"""Seconds ffprobe may take. It reads headers only; anything slower is stuck (a dead share)."""

FRAME_TIMEOUT = 60.0
"""Seconds to seek to and decode one picture (a poster frame for thumbnails)."""

VERSION_TIMEOUT = 20.0
"""Seconds a tool may take to say its version: a virus scanner may look at it first."""

DECODE_TIMEOUT_BASE = 60.0
DECODE_TIMEOUT_PER_SECOND = 2.0
"""Decoding may take ``BASE + PER_SECOND x duration`` seconds (see :func:`decode_timeout`).

Decoding is usually many times faster than playing, but a 4K HEVC file on a slow computer
is not, and a limit that does not grow with the length would fail every long recording.
"""

STDERR_LIMIT = 4096
"""Bytes of the tool's messages kept: enough for the error, bounded for a chatty decoder."""

PROBE_OUTPUT_LIMIT = 16 * 1024 * 1024
"""Largest ffprobe answer accepted. Real files give a few kilobytes."""

PICTURE_LIMIT = 32 * 1024 * 1024
"""Largest cover picture taken out of a sound file. Real covers are a few megabytes at most."""

AUDIO_CHUNK_SECONDS = 1.0
"""Length of each block :func:`audio` yields."""

POLL_SECONDS = 0.05
"""How often a wait looks at the cancel check and the clock: cancelling takes about this long."""

_QUEUE_CHUNKS = 8
"""Blocks read ahead of the consumer. Bounded, so a slow consumer pauses the decoder."""

INPUT_FORMATS = (
    "mov",  # mp4, m4v, mov, 3gp, 3g2, m4a
    "matroska",  # mkv, webm
    "avi",
    "mpegts",  # camcorder streams with another extension
    "asf",  # wma
    "mp3",
    "flac",
    "aac",
    "ogg",  # ogg, oga, opus
    "wav",
    "amr",
    "aiff",  # aif, aiff
    "wv",  # WavPack
    "ape",  # Monkey's Audio
)
"""Containers ffmpeg may open: the formats of the extensions MediaSift reads.

Anything else is refused, and that is the point: playlists such as HLS or ffconcat make the
demuxer open other files or URLs, and ``image2`` reads file-name patterns.
"""

_COMMON = ["-hide_banner", "-loglevel", "error"]
_EPOCH_YEARS = 1971
"""Container dates before this year are the "zero" dates of cameras without a clock (1904, 1970)."""


# --------------------------------------------------------------------------- finding the tools


@dataclass(frozen=True, slots=True)
class Tools:
    """Where ffmpeg and ffprobe are; None when not found. ``problem`` says why, for people."""

    ffmpeg: Path | None = None
    ffprobe: Path | None = None
    problem: str | None = None

    @property
    def available(self) -> bool:
        """True when both programs were found: video needs both."""
        return self.ffmpeg is not None and self.ffprobe is not None


_lock = threading.Lock()
_settings: tuple[str | None, str | None] = (None, None)
_found: Tools | None = None


def configure(ffmpeg: str | None = None, ffprobe: str | None = None) -> None:
    """Use these programs from now on. Empty or None means "look on PATH".

    The next :func:`tools` call looks for them again; until then nothing is checked, so this
    is cheap and never fails.
    """
    global _settings, _found
    with _lock:
        _settings = (ffmpeg or None, ffprobe or None)
        _found = None


def tools() -> Tools:
    """The programs found for the current settings, looked up once and then remembered."""
    global _found
    with _lock:
        if _found is None:
            _found = _find(*_settings)
        return _found


def available() -> bool:
    """True when both ffmpeg and ffprobe can be used. Never raises."""
    try:
        return tools().available
    except Exception:  # noqa: BLE001 - availability is a yes or no, whatever went wrong
        return False


def _find(ffmpeg: str | None, ffprobe: str | None) -> Tools:
    found_ffmpeg, ffmpeg_problem = _find_one("ffmpeg", ffmpeg)
    found_ffprobe, ffprobe_problem = _find_one("ffprobe", ffprobe)
    problems = [p for p in (ffmpeg_problem, ffprobe_problem) if p]
    return Tools(found_ffmpeg, found_ffprobe, "; ".join(problems) or None)


def _find_one(name: str, explicit: str | None) -> tuple[Path | None, str | None]:
    """An explicit path must exist: falling back to PATH would hide a wrong setting."""
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.absolute(), None
        return None, f"{name} was not found at {explicit} (the [tools] {name} setting)"
    located = shutil.which(name)
    if located:
        return Path(located), None
    return None, f"{name} was not found on PATH: install FFmpeg, or set [tools] {name}"


def _tool(name: str) -> Path:
    found = tools()
    path = found.ffmpeg if name == "ffmpeg" else found.ffprobe
    if path is None:
        problem = found.problem or f"{name} was not found"
        raise ReaderError(f"video cannot be read: {problem}", kind="unavailable")
    return path


# --------------------------------------------------------------------------- the runner


Cancelled = Callable[[], bool]

_EOF = object()


class _Process:
    """One running tool, its output read by threads so that waiting can be bounded.

    Pipes cannot be waited on with a time-out on Windows, so a thread reads stdout into a
    small queue and another keeps the last bytes of stderr (which must be drained, or a
    chatty tool blocks). :meth:`close` kills the process and whatever it started if it still
    runs, waits for it and joins the threads.
    """

    def __init__(self, cmd: Sequence[str], chunk_size: int) -> None:
        try:
            self._proc, self._family = _start(cmd)
        except OSError as exc:
            raise ReaderError(f"cannot start {cmd[0]}: {exc}", kind="unavailable") from exc
        self.chunks: queue.Queue[object] = queue.Queue(_QUEUE_CHUNKS)
        self._stop = threading.Event()
        self._stderr = bytearray()
        self._threads = [
            threading.Thread(target=self._pump, args=(chunk_size,), daemon=True),
            threading.Thread(target=self._drain, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _pump(self, chunk_size: int) -> None:
        stdout = self._proc.stdout
        assert stdout is not None
        try:
            while not self._stop.is_set():
                data = stdout.read(chunk_size)  # exactly chunk_size bytes, unless at the end
                if not data:
                    break
                self._put(data)
        except (OSError, ValueError):
            pass  # the pipe was closed under us: the process is being killed
        finally:
            self._put(_EOF)

    def _put(self, item: object) -> None:
        while not self._stop.is_set():
            try:
                self.chunks.put(item, timeout=POLL_SECONDS)
                return
            except queue.Full:
                continue

    def _drain(self) -> None:
        stderr = self._proc.stderr
        assert stderr is not None
        try:
            while data := stderr.read(STDERR_LIMIT):
                self._stderr += data
                del self._stderr[:-STDERR_LIMIT]
        except (OSError, ValueError):
            pass

    @property
    def stderr(self) -> str:
        """The last messages of the tool, once it has ended and they have all been read.

        The process can end before the thread reading its stderr has seen the last bytes; a
        message read too early would lose the line that says what went wrong.
        """
        self._threads[1].join(timeout=5.0)
        return bytes(self._stderr).decode("utf-8", errors="replace").strip()

    def poll(self) -> int | None:
        return self._proc.poll()

    def close(self) -> None:
        """Kill the process if it still runs, wait for it and release everything."""
        self._stop.set()
        if self._proc.poll() is None:
            _kill(self._proc, self._family)
        if self._family is not None:
            self._family.close()
        self._proc.wait()
        for thread in self._threads:
            thread.join(timeout=5.0)
        for pipe in (self._proc.stdout, self._proc.stderr):
            if pipe is not None:
                pipe.close()


class _Family(Protocol):
    """A program and everything it starts, ended together."""

    def end(self) -> bool:
        """End them all; False when that was not possible."""
        ...

    def close(self) -> None: ...


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _CREATE_SUSPENDED = 0x4
    _EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
    _KILL_ON_CLOSE = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

    class _Limits(ctypes.Structure):
        """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only ``flags`` is used."""

        _fields_ = (
            ("times", ctypes.c_int64 * 2),
            ("flags", wintypes.DWORD),
            ("sizes", ctypes.c_size_t * 2),
            ("active", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("classes", wintypes.DWORD * 2),
            ("counters", ctypes.c_uint64 * 6),
            ("memory", ctypes.c_size_t * 4),
        )

    class _JobObject:
        """A Windows job object: it holds a process and everything that process starts.

        Windows ends them all when the last handle is closed, so nothing is left running even
        when MediaSift itself is killed.
        """

        def __init__(self) -> None:
            self._dll = ctypes.WinDLL("kernel32", use_last_error=True)
            self._dll.CreateJobObjectW.restype = wintypes.HANDLE
            self._handle: wintypes.HANDLE | None = None
            handle = self._dll.CreateJobObjectW(None, None)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = wintypes.HANDLE(handle)
            limits = _Limits(flags=_KILL_ON_CLOSE)
            if not self._dll.SetInformationJobObject(
                self._handle, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                error = ctypes.WinError(ctypes.get_last_error())
                self.close()
                raise error

        def add(self, process: int) -> None:
            if not self._dll.AssignProcessToJobObject(self._handle, wintypes.HANDLE(process)):
                raise ctypes.WinError(ctypes.get_last_error())

        def end(self) -> bool:
            return bool(self._dll.TerminateJobObject(self._handle, 1))

        def close(self) -> None:
            if self._handle is not None:
                self._dll.CloseHandle(self._handle)
                self._handle = None

    def _in_a_job(process: subprocess.Popen[bytes]) -> _JobObject | None:
        """Put a suspended process into a job object and let it run.

        Suspended, because it could otherwise start a child before it is in the job. Without a
        job (an unusual system may refuse one) it runs all the same, and ``taskkill`` ends it.
        """
        handle = int(process._handle)  # type: ignore[attr-defined]
        family: _JobObject | None = None
        try:
            family = _JobObject()
            family.add(handle)
        except OSError:
            if family is not None:
                family.close()
            family = None
        # A process started by subprocess has no thread handle left to resume it by.
        if ctypes.WinDLL("ntdll").NtResumeProcess(wintypes.HANDLE(handle)) < 0:
            process.kill()
            process.wait()
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
            if family is not None:
                family.close()
            raise OSError("the program could not be resumed after its start")
        return family


def _start(cmd: Sequence[str]) -> tuple[subprocess.Popen[bytes], _Family | None]:
    """Start ``cmd`` (an argument list, never a shell) with no input and piped output.

    On Windows without a console window, so the window app never flashes one, and in a job
    object; elsewhere in a session of its own. Both let :func:`_kill` end it together with
    anything it started.
    """
    if sys.platform == "win32":
        process = subprocess.Popen(
            list(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_environment(),
            creationflags=subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED,
        )
        return process, _in_a_job(process)
    process = subprocess.Popen(
        list(cmd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_environment(),
        start_new_session=True,
    )
    return process, None


def _kill(process: subprocess.Popen[bytes], family: _Family | None = None) -> None:
    """End ``process`` and the programs it started, then make sure of the process itself.

    The programs on PATH are often launchers: Chocolatey's and Scoop's shims on Windows start
    the real ffmpeg as a child and wait for it; wrapper scripts do the same on Linux. Killing
    only the launcher would leave the decoder running, holding our pipes.
    """
    if family is not None and family.end():
        return
    if sys.platform == "win32":
        # Another program, which a busy computer may take many seconds to start.
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                [str(taskkill), "/F", "/T", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=child_environment(),
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=10,
                check=False,
            )
    else:
        with suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()


class _Clock:
    """Time spent waiting for the tool, not time the consumer spends with what it yielded.

    A consumer that hashes each frame slowly must not make a healthy decoder time out.
    """

    def __init__(self, limit: float, cancelled: Cancelled | None, what: str) -> None:
        self.limit = limit
        self.waited = 0.0
        self.cancelled = cancelled
        self.what = what

    def check(self) -> None:
        if self.cancelled is not None and self.cancelled():
            raise JobCancelled(f"cancelled while {self.what}")
        if self.waited > self.limit:
            raise ReaderError(
                f"{self.what} took longer than {self.limit:g} seconds", kind="timeout"
            )

    def slice(self) -> float:
        return max(0.001, min(POLL_SECONDS, self.limit - self.waited + 0.001))


def _stream(
    cmd: Sequence[str],
    *,
    chunk_size: int,
    timeout: float,
    cancelled: Cancelled | None,
    what: str,
    failed: Callable[[int, str], ReaderError],
) -> Generator[bytes, None, None]:
    """Run ``cmd`` and yield its output in blocks of ``chunk_size`` (the last may be shorter).

    The process starts on the first ``next()``. A time-out raises ``ReaderError(timeout)``,
    a cancel ``JobCancelled``, a non-zero exit ``failed(code, stderr)``; in every case, and
    when the consumer stops early, the process is killed and waited for before anything
    propagates.
    """
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")
    clock = _Clock(timeout, cancelled, what)
    process = _Process(cmd, chunk_size)
    try:
        while True:
            clock.check()
            started = time.monotonic()
            try:
                item = process.chunks.get(timeout=clock.slice())
            except queue.Empty:
                continue
            finally:
                clock.waited += time.monotonic() - started
            if item is _EOF:
                break
            assert isinstance(item, bytes)
            clock.check()
            yield item
        while (code := process.poll()) is None:
            clock.check()
            started = time.monotonic()
            time.sleep(min(clock.slice(), 0.01))
            clock.waited += time.monotonic() - started
        if code != 0:
            raise failed(code, process.stderr)
    finally:
        process.close()


def _run(
    cmd: Sequence[str],
    *,
    timeout: float,
    cancelled: Cancelled | None,
    what: str,
    failed: Callable[[int, str], ReaderError],
    limit: int,
) -> bytes:
    """All of the output of ``cmd``, through :func:`_stream`; more than ``limit`` is corrupt."""
    output = bytearray()
    blocks = _stream(
        cmd, chunk_size=65536, timeout=timeout, cancelled=cancelled, what=what, failed=failed
    )
    try:
        for block in blocks:
            output += block
            if len(output) > limit:
                raise ReaderError(f"{what} gave an unexpectedly long answer", kind="corrupt")
    finally:
        blocks.close()
    return bytes(output)


def version(tool: Path) -> str:
    """The version ``tool`` gives, by starting it. ``ReaderError`` when it does not run."""

    def failed(code: int, stderr: str) -> ReaderError:
        return ReaderError(stderr or f"it ended with code {code}", kind="unavailable")

    answer = _run(
        [str(tool), "-version"],
        timeout=VERSION_TIMEOUT,
        cancelled=None,
        what=tool.name,
        failed=failed,
        limit=PROBE_OUTPUT_LIMIT,
    )
    found = re.match(rb"\S+ version (\S+)", answer)
    if found is None:
        raise ReaderError("it does not answer as FFmpeg does", kind="unavailable")
    return found[1].decode("ascii", errors="replace")


# --------------------------------------------------------------------------- inputs and errors


def _input(path: Path) -> Path:
    """The absolute path of a readable, non-empty regular file.

    Raises ``io`` when it cannot be read, ``empty`` for a file of 0 bytes. ``absolute()``,
    not ``abspath``: on Windows ``abspath`` drops trailing dots and spaces, naming another file.
    """
    absolute = Path(path).absolute()
    try:
        st = Path(fs_path(absolute)).stat()
    except (OSError, ValueError) as exc:
        raise ReaderError(f"cannot open the file: {exc}", kind="io") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ReaderError("not a regular file", kind="io")
    if st.st_size == 0:
        raise ReaderError("the file is empty", kind="empty")
    return absolute


_INPUT_OPTIONS = ("-protocol_whitelist", "file", "-format_whitelist", ",".join(INPUT_FORMATS))
"""Before every input: local files only, and only the containers MediaSift reads."""


def _url(path: Path) -> str:
    r"""``file:`` and the exact path: whatever the name looks like, it is a local file.

    On Windows in its ``\\?\`` form (``core.paths.fs_path``), as for every other file access:
    no length limit, and a trailing dot or space stays part of the name.
    """
    return "file:" + fs_path(path)


_IO_MESSAGES = re.compile(r"no such file|permission denied|access is denied", re.IGNORECASE)


def _failure(path: Path, no_stream: str) -> Callable[[int, str], ReaderError]:
    """How a failed run is reported: a vanished file is ``io``, anything else ``corrupt``."""

    def failed(code: int, stderr: str) -> ReaderError:
        detail = stderr.splitlines()[-1] if stderr else f"exit code {code}"
        if not Path(fs_path(path)).is_file() or _IO_MESSAGES.search(stderr):
            return ReaderError(f"cannot read the file: {detail}", kind="io")
        if "matches no streams" in stderr:
            return ReaderError(no_stream, kind="corrupt")
        return ReaderError(f"not a readable video or audio file: {detail}", kind="corrupt")

    return failed


def decode_timeout(duration: float | None) -> float:
    """The default limit for decoding a file of ``duration`` seconds (unknown: none extra)."""
    seconds = duration if duration is not None and math.isfinite(duration) else 0.0
    return DECODE_TIMEOUT_BASE + DECODE_TIMEOUT_PER_SECOND * max(0.0, seconds)


# --------------------------------------------------------------------------- probing


@dataclass(frozen=True, slots=True)
class VideoStream:
    """The first video stream (cover pictures excluded). Unknown values are None.

    ``width`` and ``height`` are as stored; ``rotation`` is clockwise degrees a player turns
    the picture (0, 90, 180, 270), and ``display_width`` and ``display_height`` are the size
    after that turn. ``bit_depth`` is the bits of each colour value (8, 10...), and ``hdr`` is
    True for a picture graded for HDR screens (PQ or HLG), None when the file does not say.
    """

    index: int
    codec: str | None
    width: int | None
    height: int | None
    rotation: int
    display_width: int | None
    display_height: int | None
    avg_frame_rate: float | None
    real_frame_rate: float | None
    frame_count: int | None
    variable_frame_rate: bool
    duration: float | None
    bit_rate: int | None
    bit_depth: int | None = None
    hdr: bool | None = None


@dataclass(frozen=True, slots=True)
class AudioStream:
    """The first audio stream.

    ``tags`` (lower-case keys) are the stream's own: Ogg and Opus keep a file's tags there.
    """

    index: int
    codec: str | None
    sample_rate: int | None
    channels: int | None
    duration: float | None
    bit_rate: int | None = None
    tags: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class Chapter:
    """One chapter of an audio book or a podcast, in milliseconds."""

    start: int
    end: int
    title: str


@dataclass(frozen=True, slots=True)
class Probe:
    """What ffprobe says about a file. ``tags`` has lower-case keys; the container wins.

    ``container_tags`` are the container's alone, without those of other streams: a cover
    picture has a ``title`` and a ``comment`` of its own, which are not the file's.
    ``cover`` is the stream index of the first attached picture.
    """

    duration: float | None
    format_names: tuple[str, ...]
    bit_rate: int | None
    size: int | None
    video: VideoStream | None
    audio: AudioStream | None
    tags: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    container_tags: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    cover: int | None = None
    chapters: tuple[Chapter, ...] = ()

    @property
    def creation_time(self) -> datetime | None:
        """``creation_time`` as an aware UTC time; None when absent or a camera's zero date."""
        return parse_creation_time(self.tags.get("creation_time"))

    @property
    def content_identifier(self) -> str | None:
        """Apple's Live Photo pairing key, shared by the photo and its video."""
        return self.tags.get("com.apple.quicktime.content.identifier") or None

    @property
    def make(self) -> str | None:
        """The maker of the camera or phone."""
        return _first_tag(self.tags, "com.apple.quicktime.make", "com.android.manufacturer", "make")

    @property
    def model(self) -> str | None:
        """The camera or phone model."""
        return _first_tag(self.tags, "com.apple.quicktime.model", "com.android.model", "model")

    @property
    def location(self) -> tuple[float, float] | None:
        """Latitude and longitude from the ISO 6709 location tag, or None."""
        text = _first_tag(self.tags, "com.apple.quicktime.location.iso6709", "location")
        return parse_iso6709(text)

    @property
    def encoder(self) -> str | None:
        """The program that wrote the file, such as ``Lavf61.7.100`` or ``HandBrake 1.7.2``."""
        return _first_tag(self.tags, "encoder", "encoding_tool")


def probe(
    path: Path, *, timeout: float = PROBE_TIMEOUT, cancelled: Cancelled | None = None
) -> Probe:
    """Read the container and stream facts of ``path`` with ffprobe.

    Raises ``ReaderError``: ``unavailable`` without ffprobe, ``io`` when the file cannot be
    opened, ``empty``, ``corrupt`` when ffprobe cannot read it, ``timeout``. A file without
    a video stream is not an error here (audio files have none): ``video`` is None.
    """
    absolute = _input(path)
    cmd = [
        str(_tool("ffprobe")),
        *_COMMON,
        *_INPUT_OPTIONS,
        "-show_format",
        "-show_streams",
        "-show_chapters",
        "-of",
        "json",
        _url(absolute),
    ]
    output = _run(
        cmd,
        timeout=timeout,
        cancelled=cancelled,
        what="probing the file",
        failed=_failure(absolute, "the file has no such stream"),
        limit=PROBE_OUTPUT_LIMIT,
    )
    try:
        data = json.loads(output.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise ReaderError(f"ffprobe gave an unreadable answer: {exc}", kind="corrupt") from exc
    if not isinstance(data, dict) or not isinstance(data.get("format"), dict):
        raise ReaderError("not a readable video or audio file", kind="corrupt")
    return parse_probe(data)


def parse_probe(data: Mapping[str, Any]) -> Probe:
    """Build a :class:`Probe` from ffprobe's JSON. Never trusts a value: bad ones become None."""
    fmt = _mapping(data.get("format"))
    streams = [s for s in _sequence(data.get("streams")) if isinstance(s, Mapping)]
    videos = [s for s in streams if s.get("codec_type") == "video" and not _attached(s)]
    covers = [s for s in streams if s.get("codec_type") == "video" and _attached(s)]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    durations = [d for d in (_positive_float(s.get("duration")) for s in streams) if d]
    duration = _positive_float(fmt.get("duration")) or (max(durations) if durations else None)
    names = fmt.get("format_name")
    tags = _tags(fmt)
    for stream in streams:
        for key, value in _tags(stream).items():
            tags.setdefault(key, value)
    return Probe(
        duration=duration,
        format_names=tuple(n for n in names.split(",") if n) if isinstance(names, str) else (),
        bit_rate=_positive_int(fmt.get("bit_rate")),
        size=_positive_int(fmt.get("size")),
        video=_video(videos[0], duration) if videos else None,
        audio=_audio(audios[0]) if audios else None,
        tags=MappingProxyType(tags),
        container_tags=MappingProxyType(_tags(fmt)),
        cover=_int(covers[0].get("index")) if covers else None,
        chapters=tuple(map(_chapter, _sequence(data.get("chapters")))),
    )


def _chapter(item: object) -> Chapter:
    found = _mapping(item)
    start, end = (_float(found.get(name)) or 0.0 for name in ("start_time", "end_time"))
    return Chapter(round(start * 1000), round(end * 1000), _tags(found).get("title", ""))


def _attached(stream: Mapping[str, Any]) -> bool:
    return bool(_mapping(stream.get("disposition")).get("attached_pic"))


def _video(stream: Mapping[str, Any], duration: float | None) -> VideoStream:
    width = _positive_int(stream.get("width"))
    height = _positive_int(stream.get("height"))
    rotation = _rotation(stream)
    turned = rotation in (90, 270)
    avg = _rate(stream.get("avg_frame_rate"))
    real = _rate(stream.get("r_frame_rate"))
    own_duration = _positive_float(stream.get("duration"))
    return VideoStream(
        index=_int(stream.get("index")),
        codec=_text(stream.get("codec_name")),
        width=width,
        height=height,
        rotation=rotation,
        display_width=height if turned else width,
        display_height=width if turned else height,
        avg_frame_rate=avg,
        real_frame_rate=real,
        frame_count=_positive_int(stream.get("nb_frames")),
        variable_frame_rate=_variable(avg, real, own_duration or duration),
        duration=own_duration,
        bit_rate=_positive_int(stream.get("bit_rate")),
        bit_depth=_bit_depth(stream),
        hdr=_hdr(stream),
    )


def _bit_depth(stream: Mapping[str, Any]) -> int | None:
    """Bits of each colour value, from ``bits_per_raw_sample`` or the name of the pixel format.

    ``yuv420p10le`` and ``p010le`` hold 10 bits, and a planar format without a number 8. Any
    other name says too little to count on.
    """
    stated = _positive_int(stream.get("bits_per_raw_sample"))
    if stated is not None and 8 <= stated <= 16:
        return stated
    found = _PIXEL_FORMAT.fullmatch(_text(stream.get("pix_fmt")) or "")
    if found is None:
        return None
    return int(next((bits for bits in found.groups() if bits), "8"))


_PIXEL_FORMAT = re.compile(
    r"(?:yuv[aj]?4\d\dp|gbrp|nv(?:12|16|21|24))(\d{1,2})?(?:le|be)?|p[024](1[0246])(?:le|be)"
)
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})


def _hdr(stream: Mapping[str, Any]) -> bool | None:
    """Whether the transfer curve is one of the two HDR ones; None when it is not stated."""
    transfer = _text(stream.get("color_transfer"))
    return None if transfer in (None, "unknown") else transfer in _HDR_TRANSFERS


def _audio(stream: Mapping[str, Any]) -> AudioStream:
    return AudioStream(
        index=_int(stream.get("index")),
        codec=_text(stream.get("codec_name")),
        sample_rate=_positive_int(stream.get("sample_rate")),
        channels=_positive_int(stream.get("channels")),
        duration=_positive_float(stream.get("duration")),
        bit_rate=_positive_int(stream.get("bit_rate")),
        tags=MappingProxyType(_tags(stream)),
    )


def _rotation(stream: Mapping[str, Any]) -> int:
    """Clockwise display rotation, normalised to 0, 90, 180 or 270.

    The display matrix (ffprobe's ``rotation``) counts counter-clockwise; the ``rotate``
    tag that older muxers wrote counts clockwise.
    """
    clockwise: float | None = None
    for side in _sequence(stream.get("side_data_list")):
        if isinstance(side, Mapping) and side.get("side_data_type") == "Display Matrix":
            value = _float(side.get("rotation"))
            if value is not None:
                clockwise = -value
                break
    if clockwise is None:
        clockwise = _float(_tags(stream).get("rotate"))
    if clockwise is None:
        return 0
    return round(clockwise / 90) * 90 % 360


def _variable(avg: float | None, real: float | None, duration: float | None) -> bool:
    """True when the average rate is noticeably below or above the base rate.

    "Noticeably": more than 1% apart and more than one frame over the whole duration, so a
    constant-rate clip whose length is not a whole number of frames does not count.
    """
    if avg is None or real is None:
        return False
    difference = abs(avg - real)
    if difference <= 0.01 * real:
        return False
    return duration is None or difference * duration > 1.0


# --------------------------------------------------------------------------- tags


def parse_creation_time(value: object) -> datetime | None:
    """A container's creation time as an aware UTC datetime. QuickTime times are UTC.

    The zero dates of cameras without a clock (1904-01-01, 1970-01-01) and anything before
    1971 are ignored: no digital video carries such a date honestly.
    """
    text = _text(value)
    if text is None:
        return None
    # ffmpeg 9 joins a tag found in several places with ";": the first real date counts.
    for part in text.split(";"):
        parsed = _creation(part)
        if parsed is not None:
            return parsed
    return None


def _creation(text: str) -> datetime | None:
    found = _CREATION.fullmatch(text.strip())
    if found is None:
        return None
    year, month, day, hour, minute, second, fraction, zone = found.groups()
    try:
        parsed = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second))
    except ValueError:
        return None
    if fraction:
        parsed = parsed.replace(microsecond=int(fraction[:6].ljust(6, "0")))
    parsed = parsed.replace(tzinfo=UTC) - _offset(zone)
    return None if parsed.year < _EPOCH_YEARS else parsed


# Date, "T" or a space, time, any number of fraction digits, then "Z", "UTC", or an offset
# with or without a colon. ffmpeg builds and cameras write all of these.
_CREATION = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:[.,](\d+))?"
    r"\s*(Z|UTC|[+-]\d{2}(?::?\d{2})?)?",
    re.IGNORECASE,
)


def _offset(zone: str | None) -> timedelta:
    """The offset from UTC that ``zone`` names; none (UTC) when it is missing or ``Z``."""
    if zone is None or zone.upper() in ("Z", "UTC"):
        return timedelta()
    digits = zone[1:].replace(":", "")
    minutes = int(digits[:2]) * 60 + (int(digits[2:4]) if len(digits) > 2 else 0)
    return timedelta(minutes=minutes if zone[0] == "+" else -minutes)


_ISO6709 = re.compile(r"\s*([+-])(\d+(?:\.\d*)?)([+-])(\d+(?:\.\d*)?)")


def parse_iso6709(value: object) -> tuple[float, float] | None:
    """Latitude and longitude from ISO 6709 text such as ``+30.0444+031.2357+020.000/``.

    Degrees, degrees and minutes (``+DDMM.M``) and degrees, minutes and seconds are told apart
    by the number of whole digits. (0, 0) means "no fix", as in EXIF.
    """
    text = _text(value)
    match = _ISO6709.match(text) if text else None
    if match is None:
        return None
    lat_sign, lat_text, lon_sign, lon_text = match.groups()
    lat = _iso_angle(lat_text, 2, 90.0)
    lon = _iso_angle(lon_text, 3, 180.0)
    if lat is None or lon is None or (lat == 0.0 and lon == 0.0):
        return None
    return (-lat if lat_sign == "-" else lat), (-lon if lon_sign == "-" else lon)


def _iso_angle(text: str, degree_digits: int, limit: float) -> float | None:
    whole, _, fraction = text.partition(".")
    tail = float("0." + fraction) if fraction else 0.0
    extra = len(whole) - degree_digits
    if extra == 0:
        degrees = int(whole) + tail
    elif extra == 2:
        degrees = int(whole[:degree_digits]) + (int(whole[degree_digits:]) + tail) / 60
    elif extra == 4:
        minutes = int(whole[degree_digits : degree_digits + 2])
        seconds = int(whole[degree_digits + 2 :]) + tail
        degrees = int(whole[:degree_digits]) + minutes / 60 + seconds / 3600
    else:
        return None
    return degrees if degrees <= limit else None


def _first_tag(tags: Mapping[str, str], *keys: str) -> str | None:
    for key in keys:
        value = _text(tags.get(key))
        if value is not None:
            return value
    return None


def _tags(holder: Mapping[str, Any]) -> dict[str, str]:
    found: dict[str, str] = {}
    for key, value in _mapping(holder.get("tags")).items():
        if isinstance(key, str) and isinstance(value, str | int | float):
            found.setdefault(key.lower(), str(value))
    return found


# --------------------------------------------------------------------------- careful values


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: object) -> Sequence[Any]:
    return value if isinstance(value, list) else []


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.replace("\x00", "").strip()
    return cleaned if cleaned and cleaned.upper() != "N/A" else None


def _float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _positive_float(value: object) -> float | None:
    number = _float(value)
    return number if number is not None and number > 0 else None


def _positive_int(value: object) -> int | None:
    number = _positive_float(value)
    return int(number) if number is not None and number >= 1 else None


def _int(value: object) -> int:
    number = _float(value)
    return int(number) if number is not None else 0


def _rate(value: object) -> float | None:
    """A frame rate such as ``30000/1001``; ``0/0`` and nonsense give None."""
    text = _text(value)
    if text is None:
        return None
    numerator, _, denominator = text.partition("/")
    top = _positive_float(numerator)
    bottom = _positive_float(denominator) if denominator else 1.0
    return top / bottom if top is not None and bottom is not None else None


# --------------------------------------------------------------------------- decoding


@dataclass(frozen=True, slots=True)
class Frame:
    """One sampled picture: ``time`` in seconds from the start, ``gray`` 8-bit, row by row."""

    time: float
    gray: bytes


def _ratio(value: float, name: str) -> str:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number")
    fraction = Fraction(value).limit_denominator(1_000_000)
    return f"{fraction.numerator}/{fraction.denominator}"


def _seconds(value: float) -> str:
    return f"{value:.6f}"


def _window(start: float, duration: float | None) -> tuple[list[str], list[str]]:
    """``-ss`` before the input (fast seeking) and ``-t`` after it."""
    if not math.isfinite(start) or start < 0:
        raise ValueError("start must be zero or more")
    before = ["-ss", _seconds(start)] if start > 0 else []
    if duration is None:
        return before, []
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be positive")
    return before, ["-t", _seconds(duration)]


def _decode_limit(path: Path, timeout: float | None, duration: float | None) -> float:
    if timeout is not None:
        return timeout
    if duration is not None:
        return decode_timeout(duration)
    return decode_timeout(probe(path).duration)


def _ffmpeg(
    path: Path, start: float, duration: float | None, *outputs: str, threads: int | None = None
) -> list[str]:
    """An ffmpeg command reading the local file ``path`` (seeking first) into ``outputs``.

    ``threads`` limits the decoder's threads; None leaves ffmpeg's choice (one per core).
    """
    before, after = _window(start, duration)
    if threads is not None:
        if threads < 1:
            raise ValueError("threads must be at least 1")
        before = [*before, "-threads", str(threads)]
    return [
        str(_tool("ffmpeg")),
        "-nostdin",
        *_COMMON,
        *_INPUT_OPTIONS,
        *before,
        "-i",
        _url(path),
        *after,
        *outputs,
        "pipe:1",
    ]


def frames(
    path: Path,
    *,
    rate: float,
    width: int,
    height: int,
    start: float = 0.0,
    duration: float | None = None,
    timeout: float | None = None,
    cancelled: Cancelled | None = None,
    threads: int | None = None,
) -> Iterator[Frame]:
    """Pictures of the first video stream sampled ``rate`` times a second, by time.

    Sampling by time (ffmpeg's ``fps`` filter) means a variable frame rate or dropped
    frames do not shift the samples. The display rotation is applied, so frames are upright;
    each is scaled with an area filter to exactly ``width`` x ``height`` 8-bit gray.
    ``timeout`` defaults to :func:`decode_timeout` of ``duration``, or of the file's
    duration (one extra ffprobe run). A short last block is dropped. ``threads`` limits the
    decoder's threads, for callers that run several decoders at once.

    Problems with the file and the tools are raised here, like :func:`probe`; ffmpeg starts
    on the first ``next()``, and decoding errors (a file without a video stream is
    ``corrupt``), the time-out and a cancel are raised from the iteration.
    """
    if width < 1 or height < 1:
        raise ValueError("width and height must be at least 1")
    if threads is not None and threads < 1:
        raise ValueError("threads must be at least 1")
    filters = f"fps={_ratio(rate, 'rate')},scale={width}:{height}:flags=area,format=gray"
    _window(start, duration)  # refuses a bad window before anything is opened
    absolute = _input(path)
    limit = _decode_limit(absolute, timeout, duration)
    outputs = ("-map", "0:V:0", "-vf", filters, "-f", "rawvideo", "-pix_fmt", "gray")
    cmd = _ffmpeg(absolute, start, duration, *outputs, threads=threads)
    size = width * height
    blocks = _stream(
        cmd,
        chunk_size=size,
        timeout=limit,
        cancelled=cancelled,
        what="decoding the video",
        failed=_failure(absolute, "the file has no video stream"),
    )
    return _frames(blocks, size, start, rate)


def _frames(
    blocks: Generator[bytes, None, None], size: int, start: float, rate: float
) -> Iterator[Frame]:
    with closing(blocks):
        for number, block in enumerate(blocks):
            if len(block) == size:
                yield Frame(start + number / rate, block)


def frame_rgb(
    path: Path,
    at: float,
    max_side: int,
    timeout: float = FRAME_TIMEOUT,
    *,
    info: Probe | None = None,
    cancelled: Cancelled | None = None,
) -> tuple[int, int, bytes]:
    """One upright RGB picture near ``at`` seconds: ``(width, height, rgb bytes)``.

    Reduced so its longer side is at most ``max_side``, aspect kept. Seeks before decoding,
    which is fast and close enough for a thumbnail. When nothing can be decoded there
    (``at`` past the end), the first picture is taken. ``info`` saves probing the file again.
    """
    if max_side < 1:
        raise ValueError("max_side must be at least 1")
    absolute = _input(path)
    found = info if info is not None else probe(absolute, timeout=min(timeout, PROBE_TIMEOUT))
    video = found.video
    if video is None or video.display_width is None or video.display_height is None:
        raise ReaderError("the file has no video stream", kind="corrupt")
    width, height = _fit(video.display_width, video.display_height, max_side)
    data = _one_frame(absolute, at, width, height, timeout, cancelled)
    if data is None and at > 0:
        data = _one_frame(absolute, 0.0, width, height, timeout, cancelled)
    if data is None:
        raise ReaderError("no picture could be decoded from the video", kind="corrupt")
    return width, height, data


def _fit(width: int, height: int, max_side: int) -> tuple[int, int]:
    scale = min(1.0, max_side / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _one_frame(
    path: Path, at: float, width: int, height: int, timeout: float, cancelled: Cancelled | None
) -> bytes | None:
    filters = f"scale={width}:{height}:flags=area,format=rgb24"
    outputs = ("-map", "0:V:0", "-frames:v", "1", "-vf", filters, "-f", "rawvideo")
    cmd = _ffmpeg(path, at, None, *outputs, "-pix_fmt", "rgb24")
    size = width * height * 3
    output = _run(
        cmd,
        timeout=timeout,
        cancelled=cancelled,
        what="decoding a picture",
        failed=_failure(path, "the file has no video stream"),
        limit=size,
    )
    return output if len(output) == size else None


def attached_picture(
    path: Path, index: int, timeout: float = FRAME_TIMEOUT, *, cancelled: Cancelled | None = None
) -> bytes:
    """The bytes of the attached picture in stream ``index``, exactly as stored in the file.

    Copied, not decoded: the caller decodes them with its own limits. More than
    :data:`PICTURE_LIMIT` bytes is ``corrupt``; other errors as for :func:`probe`.
    """
    absolute = _input(path)
    outputs = ("-map", f"0:{index:d}", "-c", "copy", "-frames:v", "1", "-f", "image2pipe")
    return _run(
        _ffmpeg(absolute, 0.0, None, *outputs),
        timeout=timeout,
        cancelled=cancelled,
        what="reading the cover picture",
        failed=_failure(absolute, "the file has no such stream"),
        limit=PICTURE_LIMIT,
    )


def audio(
    path: Path,
    *,
    rate: int,
    start: float = 0.0,
    duration: float | None = None,
    timeout: float | None = None,
    cancelled: Cancelled | None = None,
) -> Iterator[bytes]:
    """The first audio stream as mono signed 16-bit little-endian PCM at ``rate`` Hz.

    Yields blocks of :data:`AUDIO_CHUNK_SECONDS` (the last one may be shorter). Time-out,
    errors and when they are raised as in :func:`frames`; a file without audio is
    ``corrupt``.
    """
    if rate < 1:
        raise ValueError("rate must be at least 1")
    _window(start, duration)
    absolute = _input(path)
    limit = _decode_limit(absolute, timeout, duration)
    outputs = ("-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", "-f", "s16le")
    cmd = _ffmpeg(absolute, start, duration, *outputs)
    blocks = _stream(
        cmd,
        chunk_size=max(2, int(rate * AUDIO_CHUNK_SECONDS) * 2),
        timeout=limit,
        cancelled=cancelled,
        what="decoding the audio",
        failed=_failure(absolute, "the file has no audio stream"),
    )
    return _samples(blocks)


def _samples(blocks: Generator[bytes, None, None]) -> Iterator[bytes]:
    with closing(blocks):
        for data in blocks:
            whole = len(data) - len(data) % 2
            if whole:
                yield data[:whole]


# --------------------------------------------------------------------------- copying with new tags

TAG_MUXERS: Mapping[str, str] = MappingProxyType({"mp4": "ipod", "ogg": "ogg"})
"""The containers :func:`write_tagged_copy` writes, and ffmpeg's name for writing each."""

COPY_BYTES_PER_SECOND = 1_000_000
"""Slowest copying that is still believed to be working (an old USB stick)."""

_FULL_MESSAGES = re.compile(r"no space left|not enough space|quota exceeded", re.IGNORECASE)
_BRAND = re.compile(r"[A-Za-z0-9 ]{4}")
_STREAM_HASH = re.compile(r"\d+,([av]),SHA256=([0-9a-f]{64})")
_STREAM_KIND = re.compile(r"#media_type (\d+): (audio|video)")
_NUMBERED_HASH = re.compile(r"(\d+), +\d+, ([0-9a-f]{64})(?:,.*)?")


def write_tagged_copy(
    path: Path,
    output: Path,
    container: str,
    tags: Mapping[str, str | None],
    brand: str | None = None,
    *,
    cancelled: Cancelled | None = None,
) -> None:
    """Write the sound, covers, chapters and tags of ``path`` to ``output``, with some tags changed.

    Nothing is encoded again. ``tags`` are ffmpeg's names with their new text, None to leave
    the tag out. ``output`` must be an empty regular file that the caller has just made: so
    whatever goes wrong, only that file is ever written to. Its name is given to ffmpeg as
    ``file:`` and the full path, so it is never an option, another protocol or a pattern.
    ``brand`` is the four-letter kind of an MP4 file, such as "M4B " for audio books.

    ffmpeg drops what it does not know, silently: the caller has to compare the two files.
    Raises ``ReaderError``: ``disk_full``, ``write`` for anything else that ffmpeg reports,
    and the kinds of :func:`probe`; ``JobCancelled`` on cancel.
    """
    muxer = TAG_MUXERS[container]
    absolute, target = _input(path), _empty_output(output)
    cmd = [
        str(_tool("ffmpeg")),
        "-nostdin",
        "-y",  # into the empty file of the caller, checked above
        *_COMMON,
        *_INPUT_OPTIONS,
        "-i",
        _url(absolute),
        *("-map", "0:a", "-map", "0:v?", "-c", "copy"),
        *("-map_metadata", "0"),  # else it leaves out when a recording was made
        *("-fflags", "+bitexact"),  # no "written by ffmpeg" tag, no random numbers
        *_tag_arguments(container, tags),
        *_brand_arguments(container, brand),
        "-f",
        muxer,
        _url(target),
    ]
    _run(
        cmd,
        timeout=_copy_timeout(absolute),
        cancelled=cancelled,
        what="writing the copy with new tags",
        failed=_write_failure,
        limit=STDERR_LIMIT,
    )


def _empty_output(path: Path) -> Path:
    absolute = Path(path).absolute()
    try:
        st = os.lstat(fs_path(absolute))
    except (OSError, ValueError) as exc:
        raise ReaderError(f"cannot write the copy: {exc}", kind="write") from exc
    if not stat.S_ISREG(st.st_mode) or st.st_size or st.st_nlink != 1:
        raise ReaderError("the copy may only be written into a new, empty file", kind="write")
    return absolute


def _tag_arguments(container: str, tags: Mapping[str, str | None]) -> list[str]:
    # Ogg keeps the tags of a file on its stream.
    option = "-metadata:s:a:0" if container == "ogg" else "-metadata"
    arguments = []
    for key, value in tags.items():
        if not key or "=" in key or "\0" in key + (value or ""):
            raise ValueError(f"not a tag that can be written: {key!r}")
        arguments += [option, f"{key}={value or ''}"]
    return arguments


def _brand_arguments(container: str, brand: str | None) -> list[str]:
    if container != "mp4" or brand is None:
        return []
    if not _BRAND.fullmatch(brand):
        raise ValueError(f"not an MP4 brand: {brand!r}")
    return ["-brand", brand]


def _write_failure(code: int, stderr: str) -> ReaderError:
    detail = stderr.splitlines()[-1] if stderr else f"exit code {code}"
    kind = "disk_full" if _FULL_MESSAGES.search(stderr) else "write"
    return ReaderError(f"ffmpeg could not write the copy: {detail}", kind=kind)


def _copy_timeout(path: Path) -> float:
    return DECODE_TIMEOUT_BASE + Path(fs_path(path)).stat().st_size / COPY_BYTES_PER_SECOND


def stream_hashes(path: Path, *, cancelled: Cancelled | None = None) -> tuple[tuple[str, str], ...]:
    """SHA-256 of the packets of each sound ("a") and picture ("v") stream, undecoded.

    Two files with equal hashes hold the same encoded sound and covers, whatever container
    or tags are around them. Raises as :func:`probe`.
    """
    absolute = _input(path)
    outputs = ("-map", "0:a", "-map", "0:v?", "-c", "copy", "-f", "streamhash", "-hash", "sha256")
    answer = _run(
        _ffmpeg(absolute, 0.0, None, *outputs),
        timeout=_copy_timeout(absolute),
        cancelled=cancelled,
        what="comparing the sound",
        failed=_failure(absolute, "the file has no audio stream"),
        limit=PROBE_OUTPUT_LIMIT,
    )
    found = _listed_hashes(answer.decode("ascii", "replace"))
    if not any(kind == "a" for kind, _digest in found):
        raise ReaderError("ffmpeg gave no hash of the sound", kind="corrupt")
    return found


def _listed_hashes(answer: str) -> tuple[tuple[str, str], ...]:
    """The kind and hash of each stream. In older versions a line has both ("0,a,SHA256=..."); newer
    versions name the kinds first ("#media_type 0: audio"), then number the hashes ("0, 81, ...").
    """
    kinds: dict[str, str] = {}
    found = []
    for line in map(str.strip, answer.splitlines()):
        if match := _STREAM_HASH.fullmatch(line):
            found.append((match[1], match[2]))
        elif match := _STREAM_KIND.fullmatch(line):
            kinds[match[1]] = match[2][0]
        elif (match := _NUMBERED_HASH.fullmatch(line)) and match[1] in kinds:
            found.append((kinds[match[1]], match[2]))
    return tuple(found)


# --------------------------------------------------------------------------- showing and playing


PEAK_RATE = 8000
"""Samples a second a waveform is drawn from: plenty for a picture, and quick to decode."""

PCM_BLOCK_SECONDS = 0.1
"""Length of each block :func:`pcm` yields: short, so that playing starts and stops at once."""

PCM_TIMEOUT = 300.0
"""Seconds of *waiting* for ffmpeg while a file is played. Time spent playing does not count, so
this is long even for a book read aloud; it only ends a decoder that is stuck."""

_PEAK_STEP = PEAK_RATE // 100
_PEAKS_KEPT = 8  # times the points asked for


@dataclass(frozen=True, slots=True)
class Peaks:
    """The outline of a sound: ``duration`` in seconds as decoded, and equal parts of it, each
    with its lowest and highest sample from -1 to 1."""

    duration: float
    lows: tuple[float, ...]
    highs: tuple[float, ...]


def peaks(path: Path, points: int, *, cancelled: Cancelled | None = None) -> Peaks:
    """The lowest and highest sample of ``points`` equal parts of the first audio stream.

    Decoded once at :data:`PEAK_RATE`, in mono. The length a container claims can be wrong, so
    the parts are not cut from it: finer ones are kept and joined in twos whenever there are
    too many, which holds the memory constant whatever the length. Errors as for
    :func:`audio`; a stream in which nothing could be decoded is ``corrupt``.
    """
    if points < 1:
        raise ValueError("points must be at least 1")
    outline = _Outline(_PEAKS_KEPT * points)
    blocks = audio(path, rate=PEAK_RATE, cancelled=cancelled)
    for block in blocks:
        outline.add(block)
    lows, highs = outline.finish()
    if not lows:
        raise ReaderError("no sound could be decoded from the file", kind="corrupt")
    count = len(lows)
    parts = [
        slice(n * count // points, max(n * count // points + 1, (n + 1) * count // points))
        for n in range(points)
    ]
    return Peaks(
        outline.samples / PEAK_RATE,
        tuple(min(lows[part]) / 32768 for part in parts),
        tuple(max(highs[part]) / 32768 for part in parts),
    )


class _Outline:
    """Lowest and highest sample of every ``step`` samples; ``step`` doubles as sound comes in,
    so that never more than twice ``limit`` parts are held."""

    def __init__(self, limit: int) -> None:
        self.samples = 0
        self._limit = limit
        self._step = _PEAK_STEP
        self._pending = array("h")
        self._lows: list[int] = []
        self._highs: list[int] = []

    def add(self, block: bytes) -> None:
        values = array("h", block)
        if sys.byteorder == "big":
            values.byteswap()
        self.samples += len(values)
        self._pending.extend(values)
        used = len(self._pending) - len(self._pending) % self._step
        for start in range(0, used, self._step):
            self._take(self._pending[start : start + self._step])
        del self._pending[:used]
        while len(self._lows) >= 2 * self._limit and len(self._lows) % 2 == 0:
            pairs = range(0, len(self._lows), 2)
            self._lows = [min(self._lows[n : n + 2]) for n in pairs]
            self._highs = [max(self._highs[n : n + 2]) for n in pairs]
            self._step *= 2

    def _take(self, values: array[int]) -> None:
        self._lows.append(min(values))
        self._highs.append(max(values))

    def finish(self) -> tuple[list[int], list[int]]:
        """Every part, the last one with what is left over."""
        if self._pending:
            self._take(self._pending)
            self._pending = array("h")
        return self._lows, self._highs


def pcm(
    path: Path,
    *,
    rate: int,
    channels: int,
    start: float = 0.0,
    timeout: float = PCM_TIMEOUT,
    cancelled: Cancelled | None = None,
) -> Generator[bytes, None, None]:
    """The first audio stream from ``start`` seconds on, to be played while it is decoded.

    Signed 16-bit little-endian PCM at ``rate`` Hz with ``channels`` interleaved, in blocks of
    :data:`PCM_BLOCK_SECONDS` (the last may be shorter, always whole samples). ffmpeg seeks
    before decoding; from past the end nothing comes. A reader that is slow only makes ffmpeg
    wait, and closing the generator ends ffmpeg. Errors are raised as in :func:`frames`.
    """
    if rate < 1 or channels < 1:
        raise ValueError("rate and channels must be at least 1")
    _window(start, None)
    absolute = _input(path)
    outputs = ("-map", "0:a:0", "-ac", str(channels), "-ar", str(rate), "-c:a", "pcm_s16le")
    frame = 2 * channels
    blocks = _stream(
        _ffmpeg(absolute, start, None, *outputs, "-f", "s16le"),
        chunk_size=max(1, int(rate * PCM_BLOCK_SECONDS)) * frame,
        timeout=timeout,
        cancelled=cancelled,
        what="decoding the audio",
        failed=_failure(absolute, "the file has no audio stream"),
    )
    return _whole_samples(blocks, frame)


def _whole_samples(
    blocks: Generator[bytes, None, None], frame: int
) -> Generator[bytes, None, None]:
    with closing(blocks):
        for data in blocks:
            whole = len(data) - len(data) % frame
            if whole:
                yield data[:whole]
