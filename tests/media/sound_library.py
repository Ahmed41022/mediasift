"""A small library of sound files, one folder for each thing the sound search must get right.

``Songs`` three formats of a tagged song, with a cover and lyrics beside them; ``Trimmed`` a
full song and a better copy without its start; ``Ends`` two copies cut at opposite ends;
``Close`` a song and the same song with somebody talking over it; ``Voice`` and ``Saved`` a
voice note and its copy; ``Tags`` two recordings of a song that only their tags connect.
"""

from __future__ import annotations

import os
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from tests.match.audio_kit import VOICE_NOTE, band, encoded
from tests.media.audio import (
    RATE,
    Samples,
    retag,
    sentence,
    speech,
    trim_samples,
    with_cover,
    write_wav,
)
from tests.media.images import save_jpeg, scene

SECONDS = 12.0
CUT = 1.2
"""Seconds missing from the trimmed copies: a tenth."""

FLAC, MP3, OPUS = "Songs/زهرة المدائن.flac", "Songs/song.mp3", "Songs/song (1).opus"
FULL, TRIMMED = "Trimmed/full.mp3", "Trimmed/better.flac"
NO_START, NO_END = "Ends/no start.mp3", "Ends/no end.mp3"
PLAIN, TALKED_OVER = "Close/song.wav", "Close/talked over.wav"
NOTE, SAVED = "Voice/PTT-20240102-WA0001.opus", "Saved/for mother.mp3"
STUDIO, CONCERT = "Tags/studio.mp3", "Tags/concert.m4a"
SONGS = (FLAC, MP3, OPUS, FULL, TRIMMED, NO_START, NO_END, PLAIN, TALKED_OVER, STUDIO, CONCERT)
FILES = (*SONGS, NOTE, SAVED)
BESIDE = ("Songs/cover.jpg", "Songs/song.lrc")
"""What is not sound: a picture and lyrics that go with the songs."""

SONG_TAGS = {"artist": "فيروز", "title": "زهرة المدائن", "album": "القدس في البال", "track": "1/9"}
HINT_TAGS = {"artist": "أم كلثوم", "title": "الأطلال"}

_MP3 = ("-c:a", "libmp3lame", "-b:a")
_TALK_LEVEL = 0.14
"""Loud enough to be heard, and to change about 0.195 of the bits: between the limit of a sure
copy (0.18) and that of any copy (0.21)."""


def build_sounds(folder: Path, work: Path) -> Path:
    """Write the library below ``folder``; ``work`` is a scratch folder outside it."""
    song, second, third, sung = (band(seed, seed, SECONDS) for seed in (11, 12, 13, 8))
    note = speech(sentence(3, 14))
    with ThreadPoolExecutor() as pool:
        made: list[Future[Any]] = [
            pool.submit(_songs, folder, work, song),
            _encoded(pool, second, work, folder / FULL, (*_MP3, "64k")),
            _encoded(pool, _cut(second, start=True), work, folder / TRIMMED, ("-c:a", "flac")),
            _encoded(pool, _cut(third, start=True), work, folder / NO_START, (*_MP3, "96k")),
            _encoded(pool, _cut(third, start=False), work, folder / NO_END, (*_MP3, "64k")),
            pool.submit(_voice, folder, work, note),
            pool.submit(_hint, band(21, 21, 9.0), work, folder / STUDIO, (*_MP3, "64k")),
            pool.submit(_hint, band(22, 22, SECONDS), work, folder / CONCERT, ("-c:a", "aac")),
        ]
        for job in made:
            job.result()
    write_wav(folder / PLAIN, 0.8 * sung)
    talk = np.resize(speech(sentence(3, 20)), sung.size)
    write_wav(folder / TALKED_OVER, 0.8 * sung + _TALK_LEVEL * talk)
    (folder / BESIDE[1]).write_text("[00:01.00] زهرة المدائن\n", encoding="utf-8")
    # The voice note is older than its copy; everything else has one date.
    for rel in (*FILES, *BESIDE):
        stamp = 1_700_000_000 if rel == NOTE else 1_710_000_000
        os.utime(folder / rel, (stamp, stamp))
    return folder


def _cut(samples: Samples, *, start: bool) -> Samples:
    return trim_samples(samples, CUT if start else 0.0, samples.size / RATE - CUT)


def _source(samples: Samples, work: Path, out: Path) -> Path:
    return write_wav(work / f"{out.parent.name} {out.stem}.wav", samples)


def _encoded(
    pool: ThreadPoolExecutor, samples: Samples, work: Path, out: Path, args: tuple[str, ...]
) -> Future[Path]:
    return pool.submit(encoded, _source(samples, work, out), _made(out), args)


def _made(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _songs(folder: Path, work: Path, samples: Samples) -> None:
    source = write_wav(work / "song.wav", samples)
    cover = save_jpeg(scene(4, (64, 64)), _made(folder / BESIDE[0]))
    plain = encoded(source, work / "plain.flac", ("-c:a", "flac"))
    retag(with_cover(plain, cover, work / "covered.flac"), folder / FLAC, SONG_TAGS)
    mp3 = encoded(source, work / "plain.mp3", (*_MP3, "128k"))
    retag(mp3, folder / MP3, SONG_TAGS)
    encoded(source, folder / OPUS, ("-c:a", "libopus", "-b:a", "48k"))


def _voice(folder: Path, work: Path, samples: Samples) -> None:
    source = write_wav(work / "note.wav", samples)
    note = encoded(source, _made(folder / NOTE), VOICE_NOTE)
    encoded(note, _made(folder / SAVED), (*_MP3, "64k"))


def _hint(samples: Samples, work: Path, out: Path, args: tuple[str, ...]) -> None:
    plain = encoded(_source(samples, work, out), work / f"plain {out.name}", args)
    retag(plain, _made(out), HINT_TAGS)
