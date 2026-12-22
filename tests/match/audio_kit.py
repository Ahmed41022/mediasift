"""Generated copies of one recording, and what must never be taken for one.

``COPIES`` lists what is done to an original; the copies are made with ffmpeg, in threads, as
each run mostly waits for its own process. :func:`band` writes pieces of music that share
some parts and not others (the beat but not the tune, the tune in another key): the hard
negatives of the audio matcher.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from concurrent.futures import Executor, Future
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import FileRecord, MatchKind, Root
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.audio_fp import (
    AUDIO_FP_VERSION,
    FEATURE_AFP,
    SAMPLE_RATE,
    Fingerprint,
    compute_fingerprint,
)
from tests.match.library import Library
from tests.media.audio import RATE, add_silence, trim_samples, write_wav
from tests.media.ffmpeg_util import FFMPEG, run_ffmpeg

Samples = NDArray[np.float32]

SECONDS = 12.0
"""Length of the generated songs: a dozen seconds judged one by one."""

_STEREO = ("-ar", "44100", "-ac", "2")

FORMATS: Mapping[str, tuple[str, ...]] = {
    "mp3 32k.mp3": ("-c:a", "libmp3lame", "-b:a", "32k"),
    "mp3 128k stereo.mp3": ("-c:a", "libmp3lame", "-b:a", "128k", *_STEREO),
    "aac 32k.m4a": ("-c:a", "aac", "-b:a", "32k"),
    "aac 96k stereo.m4a": ("-c:a", "aac", "-b:a", "96k", *_STEREO),
    "vorbis 64k.ogg": ("-c:a", "libvorbis", "-b:a", "64k"),
    "opus 32k.opus": ("-c:a", "libopus", "-b:a", "32k"),
    "wma 64k.wma": ("-c:a", "wmav2", "-b:a", "64k"),
    "flac 48 kHz.flac": ("-c:a", "flac", "-ar", "48000"),
    "wav 16 kHz.wav": ("-c:a", "pcm_s16le", "-ar", "16000"),
}
"""Other formats, bit rates, sample rates and channels, by file name."""

CHANGES: Mapping[str, tuple[str, ...]] = {
    "louder.mp3": ("-c:a", "libmp3lame", "-b:a", "64k", "-af", "volume=6dB"),
    "quieter.m4a": ("-c:a", "aac", "-b:a", "64k", "-af", "volume=-12dB"),
}
"""The sound turned up (clipping where it was loud) and down, and encoded."""

EDITS: Mapping[str, tuple[str, ...]] = {
    "silence added.mp3": ("-c:a", "libmp3lame", "-b:a", "48k"),
    "start trimmed.m4a": ("-c:a", "aac", "-b:a", "48k"),
    "end trimmed.opus": ("-c:a", "libopus", "-b:a", "48k"),
    "both trimmed.mp3": ("-c:a", "libmp3lame", "-b:a", "48k"),
}
"""Silence at both ends, and 15% of the sound cut away; see :func:`edited`."""

VOICE_NOTE = ("-c:a", "libopus", "-b:a", "16k", "-ar", "16000")
"""How WhatsApp records: Opus at about 16 kbit/s, mono, 16 kHz."""

VOICE_COPIES: Mapping[str, tuple[str, ...]] = {
    "sent on.opus": ("-c:a", "libopus", "-b:a", "16k", "-ar", "16000"),
    "saved.m4a": ("-c:a", "aac", "-b:a", "32k"),
    "converted.mp3": ("-c:a", "libmp3lame", "-b:a", "64k", "-ar", "44100"),
    "converted.ogg": ("-c:a", "libvorbis", "-b:a", "48k"),
    "converted.wav": ("-c:a", "pcm_s16le", "-ar", "8000"),
    "quieter.mp3": ("-c:a", "libmp3lame", "-b:a", "48k", "-af", "volume=-10dB"),
}
"""What becomes of a voice note, each made from the note itself: encoded twice."""

AMR_COPY = {"phone.amr": ("-c:a", "libopencore_amrnb", "-b:a", "12.2k", "-ar", "8000")}
"""Only where ffmpeg was built with an AMR encoder (:func:`has_encoder`)."""

ALL_COPIES = (*FORMATS, *CHANGES, *EDITS)
FIVE_FORMATS = ("melody.mp3", "melody.m4a", "melody.ogg", "melody.opus", "melody.flac")


def has_encoder(name: str) -> bool:
    """True when the installed ffmpeg can write this format."""
    listed = subprocess.run(
        [str(FFMPEG), "-hide_banner", "-encoders"], capture_output=True, text=True, check=False
    )
    return name in listed.stdout.split()


def edited(name: str, samples: Samples) -> Samples:
    """The samples behind a file of :data:`EDITS`: no cut falls on a step of the fingerprint."""
    length = samples.size / RATE
    if name.startswith("silence"):
        return add_silence(samples, 1.337, 0.71)
    if name.startswith("start"):
        return trim_samples(samples, 0.15 * length, length)
    if name.startswith("end"):
        return trim_samples(samples, 0.0, 0.85 * length)
    return trim_samples(samples, 0.07 * length, 0.85 * length)


def encoded(src: Path, out: Path, args: tuple[str, ...]) -> Path:
    return run_ffmpeg(["-i", str(src), *args], out)


def copies(
    pool: Executor, folder: Path, work: Path, name: str, samples: Samples
) -> dict[str, Future[Path]]:
    """``folder/name/original.wav`` and every copy of it beside it, by file name.

    The edited sources go to ``work``, outside the library.
    """
    src = write_wav(folder / name / "original.wav", samples)
    made = {
        copy: pool.submit(encoded, src, folder / name / copy, args)
        for copy, args in {**FORMATS, **CHANGES}.items()
    }
    for copy, args in EDITS.items():
        cut = write_wav(work / name / f"{copy}.wav", edited(copy, samples))
        made[copy] = pool.submit(encoded, cut, folder / name / copy, args)
    return made


def five_formats(pool: Executor, folder: Path, work: Path, samples: Samples) -> list[Future[Path]]:
    """One melody as mp3, m4a, ogg, opus and flac at the encoders' own bit rates."""
    src = write_wav(work / "melody.wav", samples)
    return [pool.submit(encoded, src, folder / name, ()) for name in FIVE_FORMATS]


# --------------------------------------------------------------------------- music in parts


def band(
    backing: int,
    lead: int | None,
    seconds: float = SECONDS,
    *,
    key: int = 0,
    tempo: float = 1.0,
    rate: int = RATE,
) -> Samples:
    """A tune (seed ``lead``, None for none) over bass and drums (seed ``backing``).

    ``key`` moves every note by semitones, ``tempo`` plays them faster: the same tune, but
    another recording. The parts are written note by note, so nothing is stretched.
    """
    count = int(seconds * rate)
    rng = np.random.Generator(np.random.PCG64(backing + 20_000))
    beat = 0.5 / tempo
    root = 55.0 * 2 ** ((int(rng.integers(0, 12)) + key) / 12)
    mix = np.zeros(count)
    for step in range(int(seconds / beat) + 1):
        pitch = root * 2 ** (int(rng.choice([0, 3, 5, 7, 10])) / 12)
        _add(mix, step * beat, _note(pitch, beat, (1.0, 0.6, 0.0, 0.4), 3.0, rate), 0.25, rate)
        for half in range(2):
            if rng.random() < 0.6:
                hit = rng.uniform(-1, 1, int(0.08 * rate))
                hit *= np.exp(-np.arange(hit.size) / (0.015 * rate))
                _add(mix, (step + half / 2) * beat, hit, 0.2, rate)
    if lead is not None:
        _add_tune(mix, lead, key, tempo, rate)
    peak = max(1e-9, float(np.abs(mix).max()))
    return (0.8 * mix / peak).astype(np.float32)


def _add_tune(mix: NDArray[np.float64], seed: int, key: int, tempo: float, rate: int) -> None:
    rng = np.random.Generator(np.random.PCG64(seed + 30_000))
    scale = np.array([0, 2, 4, 7, 9]) + int(rng.integers(0, 12))
    at = 0.0
    while at * rate < mix.size:
        length = float(rng.choice([0.15, 0.25, 0.4])) / tempo
        semitones = int(rng.choice(scale)) + 12 * int(rng.integers(0, 2)) + key
        note = _note(220.0 * 2 ** (semitones / 12), length, (1.0, 0.4, 0.2), 4.0, rate)
        _add(mix, at, note, 0.2, rate)
        at += length


def _note(
    pitch: float, seconds: float, overtones: tuple[float, ...], decay: float, rate: int
) -> NDArray[np.float64]:
    t = np.arange(int(seconds * rate)) / rate
    wave = np.zeros(t.size)
    for number, level in enumerate(overtones, start=1):
        wave += level * np.sin(2 * np.pi * pitch * number * t)
    return wave * np.exp(-decay * t / seconds)


def _add(
    mix: NDArray[np.float64], at: float, sound: NDArray[np.float64], level: float, rate: int
) -> None:
    start = int(at * rate)
    if start < mix.size:
        part = sound[: mix.size - start]
        mix[start : start + part.size] += level * part


def joined(first: Samples, second: Samples, share: float) -> Samples:
    """``share`` of the first piece, then the second one from there on."""
    cut = int(share * first.size)
    return np.concatenate([first[:cut], second[cut:]])


def loop(notes: tuple[float, ...], times: int, *, note: float = 0.25, rate: int = RATE) -> Samples:
    """A bar of notes (Hz) played over and over."""
    bar = [_note(pitch, note, (1.0, 0.3), 3.0, rate) for pitch in notes]
    return (0.5 * np.tile(np.concatenate(bar), times)).astype(np.float32)


def applause(seed: int, seconds: float = SECONDS, rate: int = RATE) -> Samples:
    """Clapping: thousands of short noise bursts at random moments."""
    rng = np.random.Generator(np.random.PCG64(seed + 80_000))
    mix = np.zeros(int(seconds * rate))
    for at in rng.uniform(0, seconds, int(60 * seconds)):
        clap = rng.uniform(-1, 1, int(0.02 * rate)) * np.exp(-np.arange(int(0.02 * rate)) / 80)
        _add(mix, float(at), clap, float(rng.uniform(0.1, 0.4)), rate)
    return np.clip(mix, -1, 1).astype(np.float32)


# --------------------------------------------------------------------------- without ffmpeg


def fingerprint(samples: Samples) -> Fingerprint:
    """The fingerprint of samples made at :data:`audio_fp.SAMPLE_RATE`."""
    return compute_fingerprint((np.clip(samples, -1, 1) * 32767).astype(np.int16), SAMPLE_RATE)


def random_sound(rng: np.random.Generator, count: int, change: float = 0.12) -> Fingerprint:
    """A made-up fingerprint whose bits change from step to step as those of music do.

    Frames overlap by seven eighths, so in real sound a bit changes in about one step of
    eight. Independent steps would have no two alike, and flatter the index.
    """
    flips = rng.random((count, 32)) < change
    flips[0] = rng.random(32) < 0.5
    bits = np.bitwise_xor.accumulate(flips, axis=0)
    values = np.packbits(bits, axis=1).view(">u4").reshape(-1).astype(np.uint32)
    return Fingerprint(values, np.zeros(count, np.bool_))


def noisy_copy(
    rng: np.random.Generator, sound: Fingerprint, ber: float, *, start: int = 0, end: int = 0
) -> Fingerprint:
    """``sound`` with ``ber`` of its bits wrong and ``start`` and ``end`` steps cut away.

    The wrong bits come in runs over time, as an encoder makes them.
    """
    count = len(sound)
    wrong = rng.random((count // 6 + 1, 32)) < ber
    noise = np.packbits(np.repeat(wrong, 6, axis=0)[:count], axis=1).view(">u4").reshape(-1)
    values = sound.values ^ noise.astype(np.uint32)
    return Fingerprint(values[start : count - end], sound.silent[start : count - end])


def plant(lib: Library, root: Root, sounds: Mapping[str, Fingerprint]) -> dict[str, FileRecord]:
    """Files named after ``sounds`` with these fingerprints stored as if they had been made.

    The matchers then have nothing to decode, so grouping is tested without ffmpeg.
    """
    for number, name in enumerate(sorted(sounds)):
        path = root.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(name.encode() * (number + 1))
    records = lib.index(root)
    FeaturesRepo(lib.db).put_many(
        FeatureValue(
            records[name].id,
            FEATURE_AFP,
            AUDIO_FP_VERSION,
            sound.to_bytes(),
            records[name].signature.size,
            records[name].signature.mtime_ns,
        )
        for name, sound in sounds.items()
    )
    return records


def named_groups(
    lib: Library, records: Mapping[str, FileRecord], kind: MatchKind
) -> list[set[str]]:
    """The stored groups of a kind, by relative path."""
    names = {record.id: rel for rel, record in records.items()}
    groups = MatchesRepo(lib.db).iter_groups(kind)
    return [{names[member.file_id] for member in group.members} for group in groups]
