"""Playing a sound file: an output of this computer, and the thread that feeds it.

The window's Qt (PySide6-Essentials) has no multimedia module, so sound goes out through what
the system has. An output is a small object with five methods (``Output``):

- ``WaveOut`` on Windows: ``waveOut`` of ``winmm``, called through ``ctypes``. No function of
  ours is given to Windows to call; a finished buffer is seen by its ``WHDR_DONE`` mark.
- ``PipeOutput`` elsewhere: the first of ``pw-play``, ``paplay`` and ``aplay`` that can take
  plain samples, fed through its input. These programs do not say how far they are, so the
  position is worked out from the clock.
- ``SilentOutput`` when neither can be used: time runs on, nothing is heard, and the caller is
  told why.

``Player`` plays one file at a time. Each play is a ``Run`` with a plain Python thread of its
own (``_play``), which reads the decoder and closes it. ``Player.switch`` goes over to another
file without a gap: the output stays open in a ``_Channel``, the new run gets its sound ready
while the old one is still heard, and then takes the output over in one step under the
channel's lock. What the old one played in the meantime is dropped from the new one's sound,
so the recording goes on where it was. The window only sets flags and reads how far the sound
got; it never waits for that lock. Nothing here knows Qt, and a failure ends up as
``Run.problem`` or ``Run.error``: a line of text for people, never an exception in the window.

By hand, for a check with real sound (tests never open a device): play a group on the Similar
sounds page; switch with 1 and 2; stop with Space; then unplug the headphones while it plays.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Generator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from mediasift.api import MediaSiftError, open_pcm
from mediasift.core.bundle import child_environment

log = logging.getLogger(__name__)

RATE = 44100
CHANNELS = 2
_SAMPLE_BYTES = 2
_BYTES_PER_SECOND = RATE * CHANNELS * _SAMPLE_BYTES
BLOCK_SECONDS = 0.1
"""Length of the blocks of silence made here; the decoder's blocks are as long."""
POLL_SECONDS = 0.01
"""How often the playing thread looks whether to stop, and how far the sound is."""
READY_SECONDS = 0.4
"""How far a file is decoded ahead of what is heard before a switch to it."""
STALL_SECONDS = 5.0
"""An output that takes nothing and plays nothing for so long has failed (it was unplugged)."""

NO_DEVICE = "no_device"
NO_PROGRAM = "no_program"
BROKEN = "broken"


class SoundError(Exception):
    """Why nothing is heard. ``kind`` is one of the codes above; the message is for the log."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class Output(Protocol):
    """Where samples go: signed 16-bit, channels interleaved. Used by one thread at a time, but
    not always by the same one."""

    def available(self) -> bool:
        """True when there is something to play on. Opens nothing."""

    def start(self, rate: int, channels: int) -> None:
        """Open it. Raises ``SoundError``."""

    def write(self, block: bytes) -> bool:
        """Take ``block`` to be played after the others; False when there is no room yet.
        Never waits. Raises ``SoundError``."""

    def played_seconds(self) -> float:
        """How much was heard since ``start``."""

    def cut(self) -> float:
        """Make way for another sound: throw away what was taken and not heard yet, where that
        is possible, and stay open. Returns when the next block will be heard, counted as in
        ``played_seconds``. Raises ``SoundError``."""

    def stop(self) -> None:
        """Silence at once, and let go of everything. Never raises; harmless when repeated."""


OutputMaker = Callable[[], Output]
PcmSource = Callable[[Path, float, int, int], Generator[bytes, None, None]]
"""``api.open_pcm``: (path, start, rate, channels). Tests give another."""


# --------------------------------------------------------------------------- by the clock


class SilentOutput:
    """Takes sound as fast as it would be played, by the clock, and lets nobody hear it."""

    ahead = 0.4
    """Seconds taken before they are due."""
    latency = 0.0
    """Seconds between taking a sample and hearing it."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._frame_rate = RATE * CHANNELS * _SAMPLE_BYTES
        self._taken = 0.0
        self._begun: float | None = None

    def available(self) -> bool:
        return True

    def start(self, rate: int, channels: int) -> None:
        self._frame_rate = rate * channels * _SAMPLE_BYTES
        self._taken = 0.0
        self._begun = None

    def write(self, block: bytes) -> bool:
        if not self._has_room():
            return False
        self._count(block)
        return True

    def played_seconds(self) -> float:
        return max(0.0, min(self._taken, self._elapsed() - self.latency))

    def cut(self) -> float:
        self._taken = self.played_seconds()
        return self._taken

    def stop(self) -> None:
        self._begun = None

    def _elapsed(self) -> float:
        return 0.0 if self._begun is None else self._clock() - self._begun

    def _has_room(self) -> bool:
        return self._taken - self._elapsed() < self.ahead

    def _count(self, block: bytes) -> None:
        late = self._elapsed() - self._taken
        if self._begun is None:
            self._begun = self._clock()
        elif late > 0:  # the decoder was slow: there was a gap, and time stood still
            self._begun += late
        self._taken += len(block) / self._frame_rate


# --------------------------------------------------------------------------- Linux


_PROGRAMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("pw-play", ("--raw", "--format=s16", "--rate={rate}", "--channels={channels}", "-")),
    (
        "paplay",
        ("--raw", "--format=s16le", "--rate={rate}", "--channels={channels}", "--latency-msec=100"),
    ),
    (
        "aplay",
        (
            *("-q", "-t", "raw", "-f", "S16_LE", "-r", "{rate}", "-c", "{channels}"),
            *("--buffer-time=100000", "-"),
        ),
    ),
)
"""Programs that play what comes in on their input, the preferred first. Each keeps about a
tenth of a second itself (what ``pw-play`` does unasked), see ``PipeOutput.latency``."""
PROGRAM_NAMES = ", ".join(name for name, _ in _PROGRAMS)


def _takes_raw(name: str, path: str) -> bool:
    """Older versions of ``pw-play`` cannot read plain samples: their help does not say so."""
    if name != "pw-play":
        return True
    try:
        told = subprocess.run(
            [path, "--help"],
            capture_output=True,
            timeout=2,
            stdin=subprocess.DEVNULL,
            env=child_environment(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return b"--raw" in told.stdout + told.stderr


class PipeOutput(SilentOutput):
    """Hands the samples to a program of the system, in a process group of its own.

    What the program was given cannot be taken back, and starting another one would leave a
    gap. So ``cut`` lets it be played, and little is given ahead: a switch is heard a moment
    later, but without a gap.
    """

    ahead = 0.05
    latency = 0.1

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        super().__init__(clock)
        self._which = which or shutil.which
        self._process: subprocess.Popen[bytes] | None = None
        self._rest = b""

    def available(self) -> bool:
        return any(self._which(name) for name, _ in _PROGRAMS)

    def command(self, rate: int, channels: int) -> list[str]:
        """The program and its arguments: a list, never a shell line."""
        for name, arguments in _PROGRAMS:
            path = self._which(name)
            if path is not None and _takes_raw(name, path):
                return [path, *(a.format(rate=rate, channels=channels) for a in arguments)]
        raise SoundError(NO_PROGRAM, f"none of {PROGRAM_NAMES} can be used")

    def start(self, rate: int, channels: int) -> None:
        super().start(rate, channels)
        self._rest = b""
        command = self.command(rate, channels)
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=child_environment(),
                bufsize=0,
                start_new_session=True,
            )
            assert self._process.stdin is not None
            _never_wait(self._process.stdin.fileno())
        except OSError as exc:
            self.stop()
            raise SoundError(BROKEN, f"{command[0]}: {exc}") from exc

    def write(self, block: bytes) -> bool:
        if not self._push():
            return False  # a part of the last block is still waiting
        if not self._has_room():
            return False
        self._rest = block
        self._count(block)
        self._push()
        return True

    def cut(self) -> float:
        return self._taken

    def _push(self) -> bool:
        """Give the program what it takes now. True when nothing is left over."""
        process = self._process
        if process is None or process.stdin is None or process.poll() is not None:
            raise SoundError(BROKEN, "the program that plays the sound has ended")
        try:
            while self._rest:
                taken = process.stdin.write(self._rest)
                if not taken:
                    return False
                self._rest = self._rest[taken:]
        except OSError as exc:
            raise SoundError(BROKEN, f"the program that plays the sound: {exc}") from exc
        return True

    def stop(self) -> None:
        super().stop()
        process, self._process = self._process, None
        if process is None:
            return
        _kill_group(process)
        if process.stdin is not None:
            with suppress(OSError):
                process.stdin.close()
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2)


def _never_wait(pipe: int) -> None:
    """A full pipe refuses more instead of holding up the playing thread."""
    if sys.platform != "win32":  # where no pipe is ever used for sound
        os.set_blocking(pipe, False)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    """End the program and anything it started."""
    if sys.platform != "win32":
        with suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)  # it leads a session of its own
    with suppress(OSError):
        process.kill()


# --------------------------------------------------------------------------- Windows


class WaveFormat(ctypes.Structure):
    """``WAVEFORMATEX``: 18 bytes, without padding."""

    _pack_ = 1
    _layout_ = "ms"
    _fields_ = (
        ("format", ctypes.c_uint16),
        ("channels", ctypes.c_uint16),
        ("rate", ctypes.c_uint32),
        ("bytes_per_second", ctypes.c_uint32),
        ("frame_bytes", ctypes.c_uint16),
        ("bits", ctypes.c_uint16),
        ("extra_bytes", ctypes.c_uint16),
    )


class WaveHeader(ctypes.Structure):
    """``WAVEHDR``: one buffer of sound. Windows sets ``flags`` when it is done with it."""

    _fields_ = (
        ("data", ctypes.c_void_p),
        ("length", ctypes.c_uint32),
        ("recorded", ctypes.c_uint32),
        ("user", ctypes.c_size_t),
        ("flags", ctypes.c_uint32),
        ("loops", ctypes.c_uint32),
        ("next", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    )


class WaveTime(ctypes.Structure):
    """``MMTIME``: a position. ``unit`` says what ``value`` counts; Windows may change it."""

    _fields_ = (
        ("unit", ctypes.c_uint32),
        ("value", ctypes.c_uint32),
        ("unused", ctypes.c_uint32),  # the rest of the union, for units we do not ask for
    )


_WAVE_MAPPER = 0xFFFFFFFF  # the device chosen in the Windows settings
_WAVE_FORMAT_PCM = 1
_CALLBACK_NULL = 0
_WHDR_DONE = 1
_TIME_MS, _TIME_SAMPLES, _TIME_BYTES = 1, 2, 4
WAVE_BUFFERS = 4
"""Blocks handed to Windows at a time: 0.4 s, enough for a busy computer. Stopping and switching
throw them away, so neither waits for them."""

_kept_for_ever: list[object] = []
"""Buffers Windows did not give back: freeing them could crash, so they stay."""


def _load_winmm() -> Any:
    if sys.platform != "win32":
        raise SoundError(NO_DEVICE, "waveOut is a part of Windows")
    winmm = ctypes.WinDLL("winmm")
    handle, header, uint = ctypes.c_void_p, ctypes.POINTER(WaveHeader), ctypes.c_uint32
    for name, arguments in {
        "waveOutGetNumDevs": (),
        "waveOutOpen": (
            ctypes.POINTER(handle),
            uint,
            ctypes.POINTER(WaveFormat),
            ctypes.c_size_t,
            ctypes.c_size_t,
            uint,
        ),
        "waveOutPrepareHeader": (handle, header, uint),
        "waveOutWrite": (handle, header, uint),
        "waveOutUnprepareHeader": (handle, header, uint),
        "waveOutGetPosition": (handle, ctypes.POINTER(WaveTime), uint),
        "waveOutReset": (handle,),
        "waveOutClose": (handle,),
    }.items():
        function = getattr(winmm, name)
        function.argtypes = arguments
        function.restype = uint
    return winmm


class WaveOut:
    """The sound device of Windows. ``load`` gives the functions of ``winmm``."""

    def __init__(self, load: Callable[[], Any] | None = None) -> None:
        self._load = load or _load_winmm
        self._winmm: Any = None
        self._handle: ctypes.c_void_p | None = None
        self._busy: deque[tuple[WaveHeader, object]] = deque()  # each header with its samples
        self._bytes_per_second = 1
        self._frame_bytes = 1
        self._finished = 0  # bytes of the buffers that came back since the last cut
        self._before = 0.0  # seconds heard until then

    def available(self) -> bool:
        try:
            return int(self._load().waveOutGetNumDevs()) > 0
        except (OSError, AttributeError, SoundError):
            return False

    def start(self, rate: int, channels: int) -> None:
        try:
            self._winmm = self._load()
        except (OSError, AttributeError) as exc:
            raise SoundError(BROKEN, f"winmm cannot be used: {exc}") from exc
        frame = channels * _SAMPLE_BYTES
        self._frame_bytes, self._bytes_per_second = frame, rate * frame
        self._finished, self._before = 0, 0.0
        sound = WaveFormat(_WAVE_FORMAT_PCM, channels, rate, rate * frame, frame, 16, 0)
        handle = ctypes.c_void_p()
        self._check(
            "waveOutOpen",
            self._winmm.waveOutOpen(
                ctypes.byref(handle), _WAVE_MAPPER, ctypes.byref(sound), 0, 0, _CALLBACK_NULL
            ),
        )
        self._handle = handle

    def write(self, block: bytes) -> bool:
        self._take_back()
        if len(self._busy) >= WAVE_BUFFERS:
            return False
        samples = ctypes.create_string_buffer(block, len(block))
        header = WaveHeader(data=ctypes.addressof(samples), length=len(block))
        size = ctypes.sizeof(WaveHeader)
        prepare, write = self._winmm.waveOutPrepareHeader, self._winmm.waveOutWrite
        self._check("waveOutPrepareHeader", prepare(self._handle, ctypes.byref(header), size))
        self._busy.append((header, samples))  # Windows reads both until it is done with them
        self._check("waveOutWrite", write(self._handle, ctypes.byref(header), size))
        return True

    def played_seconds(self) -> float:
        return self._before + self._since_cut()

    def _since_cut(self) -> float:
        self._take_back()
        done = self._finished / self._bytes_per_second
        if self._handle is None or not self._busy:
            return done  # everything written was played, whatever a driver says of the rest
        now = WaveTime(unit=_TIME_BYTES)
        if self._winmm.waveOutGetPosition(self._handle, ctypes.byref(now), ctypes.sizeof(now)):
            return done
        value = float(now.value)
        if now.unit == _TIME_BYTES:
            return value / self._bytes_per_second
        if now.unit == _TIME_SAMPLES:
            return value * self._frame_bytes / self._bytes_per_second
        return value / 1000 if now.unit == _TIME_MS else done

    def cut(self) -> float:
        heard = self.played_seconds()
        if self._handle is not None:  # Windows counts from 0 again after this
            self._check("waveOutReset", self._winmm.waveOutReset(self._handle))
            self._let_go(self._handle)
        self._finished, self._before = 0, heard
        return heard

    def stop(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        with suppress(OSError):
            self._winmm.waveOutReset(handle)
        self._let_go(handle)
        with suppress(OSError):
            self._winmm.waveOutClose(handle)

    def _let_go(self, handle: ctypes.c_void_p) -> None:
        """Let go of every buffer: a reset has marked them all as done."""
        for header, samples in self._busy:
            if not self._unprepared(handle, header):
                _kept_for_ever.append((header, samples))
        self._busy.clear()

    def _take_back(self) -> None:
        """Let go of the buffers Windows has played."""
        while self._busy and self._busy[0][0].flags & _WHDR_DONE:
            header, samples = self._busy.popleft()
            self._finished += header.length
            if self._handle is not None and not self._unprepared(self._handle, header):
                _kept_for_ever.append((header, samples))

    def _unprepared(self, handle: ctypes.c_void_p, header: WaveHeader) -> bool:
        size = ctypes.sizeof(WaveHeader)
        try:
            return not self._winmm.waveOutUnprepareHeader(handle, ctypes.byref(header), size)
        except OSError:
            return False

    @staticmethod
    def _check(what: str, result: int) -> None:
        if result:
            raise SoundError(BROKEN, f"{what} failed with {result}")


def default_output() -> Output:
    """The output for this system. Nothing is opened by making it."""
    return WaveOut() if sys.platform == "win32" else PipeOutput()


def how_played() -> str | None:
    """How sound is played here, for people; None when it cannot be. Opens no device."""
    output = default_output()
    if not output.available():
        return None
    if not isinstance(output, PipeOutput):
        return "Windows (waveOut)"
    try:
        return output.command(RATE, CHANNELS)[0]
    except SoundError:
        return None


# --------------------------------------------------------------------------- playing


@dataclass(frozen=True, slots=True)
class Part:
    """What to play: ``path`` from ``at`` seconds on, after ``lead`` seconds of silence, and
    silence again after its end until ``total`` seconds are played.

    The silence keeps the clock running where one file of a group has no sound and another
    does, so that switching between them never loses the place. ``begin``: the moment of the
    shared timeline at which the part begins.
    """

    path: Path
    at: float
    lead: float
    total: float
    begin: float = 0.0

    def blocks(self, source: PcmSource) -> Generator[bytes, None, None]:
        frame = CHANNELS * _SAMPLE_BYTES
        left = round(self.total * RATE) * frame
        lead = min(left, round(self.lead * RATE) * frame)
        yield from _silence(lead)
        left -= lead
        if left > 0:
            sound = source(self.path, self.at, RATE, CHANNELS)
            try:
                for block in sound:
                    yield block[:left]
                    left -= len(block)
                    if left <= 0:
                        break
            finally:
                sound.close()  # ends the decoder, which has the file open
        yield from _silence(left)


def _silence(count: int) -> Generator[bytes, None, None]:
    size = round(BLOCK_SECONDS * RATE) * CHANNELS * _SAMPLE_BYTES
    while count > 0:
        yield bytes(min(size, count))
        count -= size


class _Stream:
    """The sound of a part, read ahead, whose beginning can be dropped to the sample."""

    def __init__(self, blocks: Generator[bytes, None, None]) -> None:
        self._blocks = blocks
        self._ready: deque[bytes] = deque()
        self._read = 0  # bytes from the decoder
        self._gone = 0  # bytes of those that were handed out or dropped

    @property
    def reaches(self) -> float:
        """Seconds from the beginning of the part to the end of what was read."""
        return self._read / _BYTES_PER_SECOND

    def read(self) -> bool:
        """Wait for one more block of the decoder. False when there is none."""
        block = next(self._blocks, None)
        if block is None:
            return False
        self._ready.append(block)
        self._read += len(block)
        return True

    def next(self) -> bytes | None:
        if not self._ready and not self.read():
            return None
        block = self._ready.popleft()
        self._gone += len(block)
        return block

    def drop_to(self, seconds: float) -> None:
        """Go on at this moment of the part; reads on when that was not read yet."""
        until = round(seconds * RATE) * CHANNELS * _SAMPLE_BYTES
        while self._gone < until:
            block = self.next()
            if block is None:
                return
            if self._gone > until:
                rest = block[until - self._gone :]
                self._ready.appendleft(rest)
                self._gone -= len(rest)

    def close(self) -> None:
        self._blocks.close()


@dataclass(eq=False)
class Run:
    """One play, as the window sees it. The playing thread writes, the window reads.

    ``error``: why the file cannot be decoded. ``finished``: played to the end. ``over``: the
    thread has let go of the file. ``skipped``: seconds at the beginning of the part that the
    run before it played, while this one got ready.
    """

    part: Part
    channel: _Channel
    skipped: float = 0.0
    error: Exception | None = None
    finished: bool = False
    wanted_quiet: threading.Event = field(default_factory=threading.Event)
    over: threading.Event = field(default_factory=threading.Event)

    @property
    def position(self) -> float:
        """What is heard now, on the shared timeline: until this run has taken over, what the
        run before it plays. So it neither stands still nor jumps back at a switch."""
        return self.channel.position

    @property
    def played(self) -> float:
        """Seconds of the part that are over."""
        return self.position - self.part.begin

    @property
    def problem(self) -> SoundError | None:
        """Why nothing is heard; the position still runs, by the clock."""
        return self.channel.problem


class _Channel:
    """One output, the run that is heard on it, and the one that is to be heard next.

    The playing threads use the output only in here, under the lock, and only the run that is
    ``heard`` gives it sound. ``take`` changes that in one step, so two files are never mixed,
    and the time between them is what a few calls take. The window sets ``wanted`` and reads
    the attributes without the lock: each is one value, and a moment's delay does no harm.
    """

    def __init__(self, make_output: OutputMaker, begin: float) -> None:
        self.position = begin
        self.problem: SoundError | None = None
        self.heard: Run | None = None
        self.wanted: Run | None = None
        self._make_output = make_output
        self._output: Output | None = None
        self._lock = threading.Lock()
        self._zero = begin  # the moment of the timeline at which the output began to play
        self._given = begin  # up to where it was given sound
        self._patience = _Patience()

    def take(self, run: Run, stream: _Stream) -> bool:
        """Let ``run`` be heard from now on, from exactly where the last one leaves off.
        False when it is not wanted any more."""
        with self._lock:
            if self.wanted is not run or run.wanted_quiet.is_set():
                return False
            if self._output is None or self.problem is not None:  # perhaps it works again
                self._given = self.position
                self._open()
            else:
                self._cut(self._output)
            run.skipped = self._given - run.part.begin
            stream.drop_to(run.skipped)
            self.heard = run
            return True

    def give(self, run: Run, block: bytes) -> bool:
        """Play ``block`` after the others. False when there is no room yet, or when ``run`` is
        not the one that is heard."""
        with self._lock:
            if self.heard is not run or self._output is None:
                return False
            try:
                taken = self._output.write(block)
                if taken:
                    self._given += len(block) / _BYTES_PER_SECOND
                self._look(self._output)
                if not taken:
                    self._patience.check(self.position, self._given)
            except SoundError as exc:
                self._go_silent(exc)
                return False  # the block is given to the silent one next
            return taken

    def played_out(self, run: Run) -> bool:
        """Whether all that ``run`` gave was heard."""
        with self._lock:
            if self.heard is not run or self._output is None:
                return False
            try:
                self._look(self._output)
                if self.position >= self._given - POLL_SECONDS:
                    return True
                self._patience.check(self.position, self._given)
            except SoundError as exc:
                self._go_silent(exc)
            return False

    def leave(self, run: Run) -> None:
        """``run`` ends: silence, unless another one is heard by now."""
        with self._lock:
            if self.heard is not run:
                return
            self.heard = None
            output, self._output = self._output, None
            if output is not None:
                output.stop()

    def give_up(self, run: Run) -> None:
        """``run`` cannot be played: what is heard in its place ends too."""
        heard = self.heard
        if self.wanted is run and heard is not None:
            heard.wanted_quiet.set()

    def _look(self, output: Output) -> None:
        self.position = max(self.position, self._zero + output.played_seconds())

    def _cut(self, output: Output) -> None:
        try:
            self._given = self._zero + output.cut()
        except SoundError as exc:
            self._given = self.position
            self._go_silent(exc)

    def _open(self) -> None:
        """Open the system's output, or a silent one with the reason in ``problem``."""
        self._close()
        output = self._make_output()
        try:
            if not output.available():
                kind = NO_PROGRAM if isinstance(output, PipeOutput) else NO_DEVICE
                raise SoundError(kind, "there is nothing to play on")
            self._output = output
            output.start(RATE, CHANNELS)
        except SoundError as exc:
            self._go_silent(exc)
        else:
            self._zero, self.problem = self._given, None

    def _go_silent(self, problem: SoundError) -> None:
        """An output nobody hears, with the reason told: the position runs by the clock.

        It goes on from what was given, not from what was heard: the rest went down with the
        output, and the decoder is past it.
        """
        log.warning("nothing is heard: %s", problem)
        self._close()
        self.problem, self._zero = problem, self._given
        self._output = SilentOutput()
        self._output.start(RATE, CHANNELS)

    def _close(self) -> None:
        output, self._output = self._output, None
        self._patience = _Patience()
        if output is not None:
            output.stop()


_running: set[Run] = set()
_running_lock = threading.Lock()


def wait_for_sounds(seconds: float = 5.0) -> bool:
    """Wait until every play that was stopped has let go of its file. False on time-out.

    One that nobody stopped is stopped here: whoever waits wants the files free.
    """
    with _running_lock:
        runs = list(_running)
    for run in runs:
        run.wanted_quiet.set()
    until = time.monotonic() + seconds
    return all(run.over.wait(max(0.0, until - time.monotonic())) for run in runs)


class Player:
    """Plays one part at a time. ``output`` is asked for a new output for every play; a switch
    keeps the one in use."""

    run: Run | None = None

    def __init__(self, output: OutputMaker | None = None, source: PcmSource = open_pcm) -> None:
        self._output = output
        self._source = source

    def play(self, part: Part) -> Run:
        """Silence, then ``part`` from its beginning. Returns at once."""
        self.stop()
        return self._begin(part, _Channel(self._output or default_output, part.begin))

    def switch(self, part: Part) -> Run:
        """Go over to ``part`` without a gap. Returns at once.

        What is heard now goes on until the sound of ``part`` is ready. Then ``part`` is heard
        from the moment of the timeline that was reached, not from its beginning. The last
        switch counts: a part that was not ready before the next one was asked for is never
        heard.
        """
        run = self.run
        if run is None or run.over.is_set():
            return self.play(part)
        return self._begin(part, run.channel)

    def stop(self) -> None:
        """Silence, within a few hundredths of a second. Does not wait; see
        ``wait_for_sounds``."""
        run, self.run = self.run, None
        if run is None:
            return
        run.wanted_quiet.set()  # first: from here on it cannot take over any more
        heard = run.channel.heard
        if heard is not None:
            heard.wanted_quiet.set()

    def _begin(self, part: Part, channel: _Channel) -> Run:
        run = Run(part, channel)
        channel.wanted = run
        with _running_lock:
            _running.add(run)
        thread = threading.Thread(
            target=_play, args=(run, self._source), name="mediasift-sound", daemon=True
        )
        try:
            thread.start()
        except RuntimeError as exc:  # no thread to be had
            channel.problem = SoundError(BROKEN, str(exc))
            _settle(run)
        self.run = run
        return run

    def __del__(self) -> None:
        self.stop()  # a page that is let go of must not play on


def _settle(run: Run) -> None:
    run.over.set()
    with _running_lock:
        _running.discard(run)


def _play(run: Run, source: PcmSource) -> None:
    """The playing thread of one run, from starting the decoder to letting go of it."""
    channel, stream = run.channel, _Stream(run.part.blocks(source))
    try:
        _get_ready(run, stream)
        if channel.take(run, stream):
            _pump(run, stream)
    except MediaSiftError as exc:
        run.error = exc
    except Exception as exc:  # said in the window; a thread has nobody else to tell
        log.exception("playing a sound failed")
        run.error = exc
    finally:
        if run.error is not None:
            channel.give_up(run)
        # Quiet first: ending a decoder can take a moment.
        for end in (partial(channel.leave, run), stream.close):
            try:
                end()
            except Exception:
                log.exception("stopping a sound failed")
        _settle(run)


def _get_ready(run: Run, stream: _Stream) -> None:
    """Read ahead of what is heard, so that taking over never waits for the decoder."""
    channel = run.channel
    while channel.wanted is run and not run.wanted_quiet.is_set():
        reached = channel.position - run.part.begin
        stream.drop_to(reached)
        if stream.reaches >= reached + READY_SECONDS or not stream.read():
            return


def _pump(run: Run, stream: _Stream) -> None:
    """Hand over the blocks as there is room: to the end, or until quiet is wanted or another
    run is heard."""
    channel = run.channel

    def ended(wait: float) -> bool:
        return run.wanted_quiet.wait(wait) or channel.heard is not run

    while (block := stream.next()) is not None:
        while not channel.give(run, block):
            if ended(POLL_SECONDS):
                return
        if ended(0):
            return
    while not channel.played_out(run):
        if ended(POLL_SECONDS):
            return
    run.finished = True


class _Patience:
    """Gives up on an output on which nothing has moved for ``STALL_SECONDS``."""

    def __init__(self) -> None:
        self._last: Sequence[float] = ()
        self._since = time.monotonic()

    def check(self, *progress: float) -> None:
        now = time.monotonic()
        if progress != self._last:
            self._last, self._since = progress, now
        elif now - self._since > STALL_SECONDS:
            raise SoundError(BROKEN, "the sound device does not answer")
