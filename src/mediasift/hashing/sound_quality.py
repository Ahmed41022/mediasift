"""How much of the sound is really there: where it ends, how loud each pitch is, how stereo.

Lossy encoders throw away everything above some frequency, the lower the bit rate the more. A
lossless file made from such a copy keeps the hole, whatever its own numbers say. This module
listens to a few short stretches of a file and stores a :class:`SoundProfile`:

* ``levels``: the average level of each band of :data:`BAND_HZ`, up to 22 kHz;
* ``wall``: the frequency at which the sound stops as if cut with a knife, the same all
  through the file; None when it fades out by itself, as most honest sound does, or when
  there is too little high sound to tell;
* ``side``: how much the two channels differ;
* ``clipped``: turned up until the tops were cut off, which adds sound at every pitch.
* ``moves``: how much each band goes up and down, which tells music from steady noise.

**A wall is not proof of anything alone.** Music mastered with a low-pass filter, a radio
recording (15 kHz) and a file at a low sample rate have one too, and nothing in the sound tells
them from a decoded MP3. What does is another copy that has the missing part:
:func:`lacks_top` compares two profiles and is what the keeper goes by. A copy cannot have more
than its source, so the source of the copies it is compared with is never found lacking.

The numbers do not depend on how loud a file is: levels are only compared after taking out the
difference between the two files. A louder copy is therefore never better here.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from mediasift.core import ffmpeg

FEATURE_SOUND = "sound_quality"
SOUND_VERSION = 1

RATE = 44_100
"""Every file is decoded at this rate, so that the bands mean the same for all."""
_WINDOW = 4096
_HOP = _WINDOW // 2
_BINS = 20
"""Spectrum lines in a band."""
BAND_HZ = RATE / _WINDOW * _BINS
BANDS = _WINDOW // 2 // _BINS

STRETCH_SECONDS = 3.0
STRETCHES = (0.5, 0.25, 0.75, 0.12, 0.88)
"""Where the stretches begin, as shares of the length. The first two are always heard, the
others only when those leave a question open."""
WHOLE_SECONDS = 18.0
"""A file up to this long is heard whole: one run of ffmpeg instead of five."""
_TIMEOUT = 60.0

_QUIET = -110
_ROUNDING = -98
"""Level of a band of digital silence, in dB, and of the rounding noise of 16 bits."""
_AUDIBLE = -90.0
"""Below this a band holds rounding noise and no sound."""

_BELOW = 5
_SKIP = 2
"""Bands (about 1 kHz) that must be loud under a wall, and those left out above it, because
encoders and resamplers need some room (0.4 kHz) to get from everything to nothing."""
_LOWEST_WALL = 12
_TOP = 98
"""First and last band looked at for a wall: 2.6 to 21.1 kHz. Above that is the edge of what
44.1 kHz can hold, and resampled files fade there."""
WALL_DROP = 15.0
"""dB the sound falls within half a kilohertz at a wall. Music falls by 1 or 2."""
_PART_DROP = 10.0
_STEADY = 0.75
"""The drop every second must show at the wall, and the share of those seconds that do."""
_MIN_PARTS = 3

_FALL = 8
_FALLING = 6.0
"""Bands before a wall in which the fall may begin, and the dB from which it has begun."""

_MORE_BANDS = 3
_MORE_WITHIN = 8
"""A copy has sound another lacks when this many bands (0.6 kHz), of so many above the wall, go
on as the sound under it does."""
_CARRIES_ON = 6.0
_MISSING = 15.0
"""dB: how much weaker than under the wall that sound may be, and how much weaker it must be
in the file that lacks it. Music goes on across the wall nearly as loud, as a rule 4 dB less at
most; distortion and the holes of encoders are 7 dB and more below the music beside them."""
_ALIKE = 6.0
"""dB by which the copy may be louder just under the wall, after matching the loudness. More
means that noise was added on top, and the noise goes on above."""
_NOT_ADDED = 1.15
"""If all the copy has above the wall is even noise, that noise is under the wall too, and with
the file's own sound it makes up all that is there: their shares of the copy's power under the
wall add up to 1 (up to 1.1 measured). With music they add up to more, nearly 2 when it goes on
just as loud."""
_MOVES = 3.0
"""dB by which the sound of a band goes up and down within a second. Noise is steady (1.5 at
most), and the high sounds of music come and go with the notes and the beat (5 and more). Steady
high sounds are taken for noise only when the shares above add up as those of noise do."""

NO_SIDE = -60
"""``side`` of a file with the same sound in both channels, or with one channel."""
STEREO_SIDE = -26
MONO_SIDE = -45
"""dB of the difference between the channels against their sum: from the first on a file is
surely stereo, below the second surely not. The noise of a mono record played in stereo is
between them, and says nothing."""

CLIPPED_SHARE = 0.01
"""Share of samples at the very top from which a file counts as clipped. The loudest records
have a tenth of that."""

_FORMAT = f"<HbB{BANDS}b{BANDS}B"
_Levels = NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class SoundProfile:
    """What :func:`listen` heard. ``levels`` are whole dB, ``wall`` is in Hz, and ``moves``
    says how much each band goes up and down, in tenths of a dB."""

    levels: tuple[int, ...]
    wall: int | None = None
    side: int = NO_SIDE
    clipped: bool = False
    moves: tuple[int, ...] = (0,) * BANDS

    def to_bytes(self) -> bytes:
        numbers = (*self.levels, *self.moves)
        return struct.pack(_FORMAT, self.wall or 0, self.side, self.clipped, *numbers)

    @classmethod
    def from_bytes(cls, data: bytes | None) -> SoundProfile | None:
        """None for a missing or damaged value."""
        if data is None or len(data) != struct.calcsize(_FORMAT):
            return None
        wall, side, clipped, *numbers = struct.unpack(_FORMAT, data)
        levels, moves = tuple(numbers[:BANDS]), tuple(numbers[BANDS:])
        return cls(levels, wall or None, side, bool(clipped), moves)

    @property
    def is_stereo(self) -> bool:
        return self.side >= STEREO_SIDE

    @property
    def is_mono(self) -> bool:
        return self.side <= MONO_SIDE


def lacks_top(file: SoundProfile, other: SoundProfile) -> bool:
    """True when ``file`` stops at a wall and ``other``, a copy, has the sound above it.

    It must be the rest of the music and nothing else: see the limits above. A clipped file
    shows nothing, as clipping makes high sounds of its own.
    """
    if file.wall is None or other.clipped:
        return False
    wall = round(file.wall / BAND_HZ)
    mine, theirs = np.array(file.levels, float), np.array(other.levels, float)
    # The loudness is matched where music is loudest: noise reaches it last there.
    theirs = theirs - float(np.median((theirs - mine)[4 : max(5, min(20, wall - _BELOW))]))
    under, beside = (float(levels[wall - _BELOW : wall].mean()) for levels in (mine, theirs))
    if beside > under + _ALIKE:
        return False
    above = slice(wall + _SKIP, wall + _SKIP + _MORE_WITHIN)
    spare = np.minimum(
        theirs[above] - (beside - _CARRIES_ON), theirs[above] - mine[above] - _MISSING
    )
    more = (spare >= 0) & (np.array(other.levels)[above] >= _AUDIBLE)
    if np.count_nonzero(more) < _MORE_BANDS:
        return False
    if np.median(np.array(other.moves)[above][more]) >= 10 * _MOVES:
        return True
    beyond = float(np.sort(theirs[above])[-_MORE_BANDS])
    return _share(under, beside) + _share(beyond, beside) >= _NOT_ADDED


def _share(level: float, whole: float) -> float:
    """The part of the power at ``whole`` dB that ``level`` dB is, at most all of it."""
    return float(min(1.0, 10 ** ((level - whole) / 10)))


# --------------------------------------------------------------------------- listening


def listen(
    path: Path,
    duration: float | None = None,
    rate: int | None = None,
    *,
    cancelled: ffmpeg.Cancelled | None = None,
) -> SoundProfile:
    """Hear a few stretches of a local file: at most 15 seconds of it, 6 when they say enough.

    ``duration`` in seconds and the sample ``rate``, both from the metadata, save a run of
    ffprobe. A file with no sound where it was heard gives an empty profile, which tells
    nothing. Errors as for ``ffmpeg.pcm``.
    """
    if duration is None or rate is None:
        info = ffmpeg.probe(path, cancelled=cancelled)
        duration = info.duration
        rate = info.audio.sample_rate if info.audio is not None else None
    ear = _Ear(rate)
    if duration is None or duration <= WHOLE_SECONDS:
        ear.hear(_samples(path, 0.0, WHOLE_SECONDS, cancelled))
        return ear.profile()
    for number, share in enumerate(STRETCHES, start=1):
        ear.hear(_samples(path, share * duration, STRETCH_SECONDS, cancelled))
        if ear.settled(number):
            break
    return ear.profile()


def measure(samples: NDArray[np.int16], rate: int | None = None) -> SoundProfile:
    """The profile of 16-bit samples at :data:`RATE`, a column for each of two channels.

    ``rate``: the sample rate the file had before."""
    ear = _Ear(rate)
    ear.hear(samples)
    return ear.profile()


def _samples(
    path: Path, start: float, seconds: float, cancelled: ffmpeg.Cancelled | None
) -> NDArray[np.int16]:
    wanted = int(seconds * RATE) * 4
    data = bytearray()
    blocks = ffmpeg.pcm(
        path, rate=RATE, channels=2, start=start, timeout=_TIMEOUT, cancelled=cancelled
    )
    with closing(blocks):
        for block in blocks:
            data += block
            if len(data) >= wanted:
                break
    return np.frombuffer(bytes(data[:wanted]), dtype="<i2").astype(np.int16).reshape(-1, 2)


class _Ear:
    """Collects the spectrum of each second heard. ``rate``: the file's own sample rate."""

    def __init__(self, rate: int | None) -> None:
        self._half_rate = RATE if rate is None else rate / 2
        self._edge = min(BANDS, int(self._half_rate / BAND_HZ))
        self._parts: list[_Levels] = []
        self._moves: list[_Levels] = []
        self._middle = 0.0
        self._side = 0.0
        self._loudest: list[tuple[int, int]] = []

    def hear(self, samples: NDArray[np.int16]) -> None:
        if samples.size:
            self._loudest.append(_at_the_top(samples))
        for part in _seconds_of(samples):
            moments = _powers(part[:, 0]) + _powers(part[:, 1])
            both: _Levels = moments.mean(axis=0)
            # Resampling leaves a faint mirror image above half the file's own sample rate.
            both[self._edge :] = 10 ** (_ROUNDING / 10)
            if 10 * np.log10(both.max() + 1e-12) < _AUDIBLE:
                continue  # silence
            self._parts.append(both)
            self._moves.append(_decibels(moments).std(axis=0))
            voice = slice(1, _LOWEST_WALL * 2)
            self._middle += float(_powers(part.sum(axis=1) / 2).mean(axis=0)[voice].sum())
            self._side += float(_powers((part[:, 0] - part[:, 1]) / 2).mean(axis=0)[voice].sum())

    def settled(self, stretches: int) -> bool:
        """True when more would change nothing: surely stereo, with sound to the very top in two
        stretches, or a wall in three."""
        if stretches < 2:
            return False
        found = self.profile()
        if not found.is_stereo:
            return False
        if found.wall is not None:
            return stretches >= 3
        top = found.levels[_TOP - 8 : _TOP]
        before = np.mean(found.levels[_TOP - 18 : _TOP - 8])
        return min(top) > max(_AUDIBLE + 10, float(before) - _PART_DROP)

    def profile(self) -> SoundProfile:
        if not self._parts:
            return SoundProfile((_QUIET,) * BANDS)
        parts = np.stack(self._parts)
        levels = _decibels(parts.mean(axis=0))
        side = NO_SIDE
        if self._middle > 0 and self._side > 0:
            side = round(10 * float(np.log10(self._side / self._middle)))
        band = _wall(levels, _decibels(parts))
        wall = None if band is None else round(min(band * BAND_HZ, self._half_rate))
        return SoundProfile(
            tuple(int(v) for v in np.clip(np.round(levels), _QUIET, 100)),
            wall,
            max(NO_SIDE, min(100, side)),
            self._clipped(),
            tuple(int(v) for v in np.clip(np.round(10 * np.mean(self._moves, axis=0)), 0, 255)),
        )

    def _clipped(self) -> bool:
        """Judged by the loudest stretch: a quiet one shows nothing."""
        return max(self._loudest)[1] >= CLIPPED_SHARE * 1000 if self._loudest else False


def _at_the_top(samples: NDArray[np.int16]) -> tuple[int, int]:
    """The highest level reached, and how many samples in a thousand are at it."""
    size = np.abs(samples.astype(np.int32))
    top = int(size.max())
    return top, round(1000 * float(np.count_nonzero(size >= 0.999 * top)) / size.size)


def _seconds_of(samples: NDArray[np.int16]) -> Iterator[NDArray[np.float64]]:
    """Pieces of a second; what is left at the end counts when it is at least half of one."""
    for start in range(0, samples.shape[0], RATE):
        part = samples[start : start + RATE]
        if part.shape[0] >= RATE // 2:
            yield part / 32768.0


def _powers(channel: NDArray[np.float64]) -> _Levels:
    """The power of each band (columns) at each moment (rows) of a second of one channel."""
    frames = np.lib.stride_tricks.sliding_window_view(channel, _WINDOW)[::_HOP]
    window = np.hanning(_WINDOW)
    window /= np.sqrt(np.square(window).sum())
    lines = np.square(np.abs(np.fft.rfft(frames * window, axis=1)))
    bands: _Levels = lines[:, : BANDS * _BINS].reshape(len(frames), BANDS, _BINS).mean(axis=2)
    return bands


def _decibels(power: _Levels) -> _Levels:
    levels: _Levels = 10 * np.log10(power + 10 ** (_QUIET / 10))
    return levels


def _wall(levels: _Levels, parts: _Levels) -> int | None:
    """The band where the sound stops, in the average and in (nearly) every second with sound
    just under it."""
    drops = _drops(levels)
    band = int(np.argmax(drops))
    if drops[band] < WALL_DROP:
        return None
    loud = under = 0
    for part in parts:
        if part[band - _BELOW : band].mean() < _AUDIBLE + _PART_DROP:
            continue  # nothing up there in this second, so it shows nothing either way
        loud += 1
        near = _drops(part)[band - 1 : band + 2]
        under += bool(near.max() >= _PART_DROP)
    if loud < _MIN_PARTS or under < _STEADY * loud:
        return None
    return _where_it_begins(levels, band)


def _where_it_begins(levels: _Levels, band: int) -> int:
    """The first band of the fall that ends at ``band``: some encoders and resamplers begin it
    a kilohertz before nothing is left."""
    first = max(1, band - _FALL)
    steady = float(levels[max(0, first - _BELOW) : first].mean())
    while band > first and levels[band - 1] < steady - _FALLING:
        band -= 1
    return band


def _drops(levels: _Levels) -> _Levels:
    """For each band, how far the sound falls there and never comes back, in dB."""
    drops = np.zeros(BANDS)
    for band in range(_LOWEST_WALL, _TOP - _SKIP - 1):
        under = float(levels[band - _BELOW : band].mean())
        drops[band] = under - float(levels[band + _SKIP : _TOP].max())
    return drops
