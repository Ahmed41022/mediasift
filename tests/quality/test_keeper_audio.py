"""How often the best copy of a song is the one suggested to keep.

Three sets, each group with one planted best file and everything else against it: names,
folders, dates and tags are drawn at random, more often in favour of the others.

* ``files``: real files made with ffmpeg, read by the real reader and heard by the real
  measurement, through ``Library.suggest``. Among them are lossless files made from low MP3s,
  high bit rates made from low ones, mono copies and copies at a low sample rate.
* ``honest``: lossless files that sound as if something were missing (dark, quiet, a voice, a
  radio recording, a low sample rate) beside their own copies. The lossless file must win.
* ``metadata``: hundreds of groups of plain numbers, without files.

The floors are in floors_keeper_audio.json; every group that is lost is printed. Generated
sound stands in for music here: how that carries over is checked by ear at gate G8.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mediasift.api import SIMILAR_AUDIO, Library
from mediasift.core import ffmpeg
from mediasift.core.types import (
    Choice,
    FileRecord,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    MediaType,
)
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo
from mediasift.keeper import default_engine
from tests.keeper.helpers import BASE_MTIME_NS, cand
from tests.media.audio import (
    CD_RATE,
    Samples,
    lowpassed,
    noise,
    recording,
    requires_ffmpeg,
    sentence,
    speech,
    tone,
    with_cover,
    write_pcm,
)
from tests.media.ffmpeg_util import run_ffmpeg, run_ffmpeg_with_tags
from tests.media.images import save_jpeg, scene

FLOORS = json.loads(
    Path(__file__).with_name("floors_keeper_audio.json").read_text(encoding="utf-8")
)

FULL_TAGS = {"artist": "فيروز", "title": "زهرة المدائن", "album": "القدس في البال", "track": "1/9"}
SOME_TAGS = {"artist": "Fairuz", "title": "Zahrat al-Mada'en"}
MADE_UP_TAGS = {
    "artist": "Unknown artist",
    "title": "Track 01",
    "album": "Unknown album",
    "track": "0",
}
DAMAGED_TAGS = {key: text.encode("cp1256").decode("latin-1") for key, text in FULL_TAGS.items()} | {
    "track": "1/9"
}

GOOD_PLACES = ("Music", "Music/Fairuz/Al Quds", "Songs", "Music/Arabic")
BAD_PLACES = ("Downloads", "WhatsApp Audio", "Telegram Desktop", "backup/old/phone/misc")
GOOD_NAMES = ("Fairuz - Zahrat al-Mada'en", "زهرة المدائن", "01 Zahrat al-Mada'en")
BAD_NAMES = ("song (1)", "AUD-20240102-WA0007", "track copy", "videoplayback", "نسخة 3")

# --------------------------------------------------------------------------- recipes

MP3, AAC, VORBIS, OPUS = "libmp3lame", "aac", "libvorbis", "libopus"
SUFFIX = {MP3: ".mp3", AAC: ".m4a", VORBIS: ".ogg", OPUS: ".opus", "wmav2": ".wma"} | {
    "flac": ".flac",
    "pcm_s16le": ".wav",
}


@dataclass(frozen=True)
class Copy:
    """How a file is made: ``codec`` at ``kbit``, from the source or from another ``made_of``."""

    codec: str
    kbit: int | None = None
    made_of: Copy | None = None
    options: tuple[str, ...] = ()
    tags: Mapping[str, str] | None = None
    cover: bool = False
    """``tags`` None: drawn at random."""

    @property
    def arguments(self) -> list[str]:
        rate = [] if self.kbit is None else ["-b:a", f"{self.kbit}k"]
        return ["-c:a", self.codec, *rate, *self.options]


def flac(**more: Any) -> Copy:
    return Copy("flac", **more)


def wav(**more: Any) -> Copy:
    return Copy("pcm_s16le", **more)


def mp3(kbit: int, **more: Any) -> Copy:
    return Copy(MP3, kbit, **more)


MONO, LOW = ("-ac", "1"), ("-ar", "22050")
LOW_MONO = (*MONO, *LOW)

RECIPES: Sequence[tuple[str, Copy, tuple[Copy, ...]]] = (
    ("flac, flac of mp3 96", flac(), (flac(made_of=mp3(96)), mp3(128))),
    ("flac, flac of mp3 192", flac(), (flac(made_of=mp3(192)), Copy(OPUS, 96))),
    ("wav, wav of aac 96", wav(), (wav(made_of=Copy(AAC, 96)), mp3(192))),
    ("mp3 320, flac of mp3 96", mp3(320), (flac(made_of=mp3(96)), mp3(128))),
    ("mp3 256, wav of mp3 64", mp3(256), (wav(made_of=mp3(64)), mp3(96))),
    ("aac 256, flac of mp3 128", Copy(AAC, 256), (flac(made_of=mp3(128)), Copy(OPUS, 64))),
    ("vorbis 192, flac of vorbis 96", Copy(VORBIS, 192), (flac(made_of=Copy(VORBIS, 96)),)),
    ("mp3 192, mp3 320 of mp3 96", mp3(192), (mp3(320, made_of=mp3(96)), mp3(128))),
    ("mp3 320, mp3 320 of mp3 128", mp3(320), (mp3(320, made_of=mp3(128)), Copy(AAC, 96))),
    ("mp3 192, aac 256 of mp3 64", mp3(192), (Copy(AAC, 256, made_of=mp3(64)),)),
    ("flac, mono flac", flac(), (flac(options=MONO), mp3(320))),
    ("mp3 192, mono wav", mp3(192), (wav(options=MONO), mp3(160, options=MONO))),
    ("mp3 128, mono mp3 192", mp3(128), (mp3(192, options=MONO), Copy(AAC, 64))),
    ("mp3 320, wav at 22 kHz", mp3(320), (wav(options=LOW), mp3(128))),
    ("aac 192, mono flac at 22 kHz", Copy(AAC, 192), (flac(options=LOW_MONO),)),
    ("mp3 128, mp3 160 at 22 kHz", mp3(128), (mp3(160, options=LOW), mp3(96, options=LOW))),
    ("flac, lossy copies", flac(), (mp3(320), Copy(VORBIS, 256), Copy(OPUS, 128))),
    ("opus 160, older codecs", Copy(OPUS, 160), (mp3(160), Copy(AAC, 128), Copy("wmav2", 128))),
    (
        "readable tags, damaged tags",
        mp3(192, tags=SOME_TAGS),
        (mp3(192, tags=DAMAGED_TAGS), mp3(192, tags={})),
    ),
    (
        "real tags, made up tags",
        flac(tags=FULL_TAGS),
        (flac(tags=MADE_UP_TAGS, cover=True), wav(tags={})),
    ),
)
ROUNDS = 2
"""Every recipe is made this often, each time with another song, tags, names and places."""
SEED = 0
"""Change it to measure on songs, names and tags the limits were not chosen with."""

_AS_CD = ("-ar", str(CD_RATE), "-ac", "2")
_COPIES_OF_HONEST = (
    mp3(320, options=_AS_CD),
    Copy(AAC, 128, options=_AS_CD),
    Copy(VORBIS, 192, options=_AS_CD),
    Copy(OPUS, 64),
    mp3(320, options=(*_AS_CD, "-af", "volume=12dB")),
)
"""Copies that claim more than the original: more samples, more channels, more loudness."""


def _faded(samples: Samples, level: float) -> Samples:
    return (samples * level).astype(np.float32)


def _sparse() -> Samples:
    """Two short stretches of music in silence."""
    made = recording(903, 8.0, air=-30)
    made[CD_RATE : 6 * CD_RATE] = 0
    return made


def _old() -> Samples:
    """A 78 rpm record: nothing above 5 kHz but the noise of the needle, in one channel."""
    tune = lowpassed(recording(904, 6.0, air=-45), 5_000)[:, 0]
    return (0.8 * tune + 0.01 * noise(904, 6.0, CD_RATE)).astype(np.float32)


def _organ() -> Samples:
    """A synthesizer: steady tones that stop at 8 kHz, and nothing at all above."""
    return sum(
        (tone(400.0 * n, 6.0, CD_RATE) / n for n in range(1, 21)), np.zeros(6 * CD_RATE)
    ).astype(np.float32) * np.float32(0.3)


HONEST: Mapping[str, tuple[Callable[[], Samples], int, Copy]] = {
    "dark": (lambda: recording(901, 6.0, air=-75), CD_RATE, flac()),
    "very dark": (lambda: recording(911, 6.0, air=-110), CD_RATE, flac()),
    "quiet": (lambda: _faded(recording(902, 6.0, air=-45), 0.02), CD_RATE, flac()),
    "sparse": (_sparse, CD_RATE, flac()),
    "old record": (_old, CD_RATE, wav()),
    "organ": (_organ, CD_RATE, flac()),
    "voice": (lambda: speech(sentence(5, 14), rate=CD_RATE), CD_RATE, wav()),
    "voice at 22 kHz": (lambda: speech(sentence(6, 14), rate=22_050), 22_050, wav()),
    "dictation at 8 kHz": (lambda: speech(sentence(7, 14), rate=8_000), 8_000, wav()),
    "radio, 15 kHz": (lambda: lowpassed(recording(905, 6.0, air=-30), 15_000), CD_RATE, flac()),
    "mastered to 16 kHz": (
        lambda: lowpassed(recording(906, 6.0, air=-20), 16_000),
        CD_RATE,
        flac(),
    ),
    "mastered to 18 kHz": (
        lambda: lowpassed(recording(907, 6.0, air=-35), 18_000),
        CD_RATE,
        wav(),
    ),
    "from 22 kHz": (lambda: lowpassed(recording(908, 6.0, air=-25), 11_000), CD_RATE, flac()),
    "old and dull": (lambda: lowpassed(recording(909, 6.0, air=-40), 7_000), CD_RATE, flac()),
    "one channel": (lambda: recording(910, 6.0, air=-30, width=0.0), CD_RATE, flac(options=MONO)),
}

# --------------------------------------------------------------------------- making the files


@dataclass
class Planned:
    """A group before it is searched: relative paths, the first being the best file."""

    name: str
    files: list[str] = field(default_factory=list)


def _make(copy: Copy, source: Path, out: Path, work: Path, tags: Mapping[str, str]) -> None:
    """Encode ``copy``, by way of what it was made of, with its tags and cover."""
    if copy.made_of is not None:
        low = work / f"{out.parent.name} {out.stem} low{SUFFIX[copy.made_of.codec]}"
        source = run_ffmpeg(["-i", str(source), *copy.made_of.arguments], low)
    plain = work / f"{out.parent.name} {out.name}" if copy.cover else out
    run_ffmpeg_with_tags(
        ["-i", str(source), "-map_metadata", "-1", *copy.arguments], plain, dict(tags)
    )
    if copy.cover:
        with_cover(plain, work / "cover.jpg", out)


def _place(rng: np.random.Generator, *, good: bool) -> tuple[str, str]:
    """A folder and a name: mostly good ones or mostly bad ones."""
    folders = GOOD_PLACES if (rng.random() < 0.75) == good else BAD_PLACES
    names = GOOD_NAMES if (rng.random() < 0.75) == good else BAD_NAMES
    return str(rng.choice(folders)), str(rng.choice(names))


class _Maker:
    """Writes the groups below ``media``, several files at once."""

    def __init__(self, media: Path, work: Path, pool: ThreadPoolExecutor) -> None:
        self.media, self.work, self.pool = media, work, pool
        self.groups: list[Planned] = []
        self._waiting: list[Any] = []
        work.mkdir()
        save_jpeg(scene(4, (64, 64)), work / "cover.jpg")

    def group(self, name: str, source: Path, copies: Sequence[Copy], seed: int) -> None:
        """The first of ``copies`` is the best. The others get better tags and places."""
        rng = np.random.Generator(np.random.PCG64(seed))
        planned = Planned(name)
        number = len(self.groups)
        for at in rng.permutation(len(copies)):  # the ids follow the names, not the quality
            copy, best = copies[at], at == 0
            folder, stem = _place(rng, good=not best)
            file = f"{number:03}/{at}-{rng.integers(100, 999)}/{folder}/{stem}"
            file += SUFFIX[copy.codec]
            out = self.media / file
            out.parent.mkdir(parents=True, exist_ok=True)
            tags = copy.tags
            if tags is None:
                tags = {} if best and rng.random() < 0.7 else FULL_TAGS
            work = self.work / f"{number} {at}"
            work.mkdir()
            (work / "cover.jpg").write_bytes((self.work / "cover.jpg").read_bytes())
            stamp = 1_600_000_000 + int(rng.integers(0, 10**7)) + (10**7 if best else 0)
            self._waiting.append(self.pool.submit(self._file, copy, source, out, work, tags, stamp))
            planned.files.insert(0 if best else len(planned.files), file)
        self.groups.append(planned)

    @staticmethod
    def _file(
        copy: Copy, source: Path, out: Path, work: Path, tags: Mapping[str, str], stamp: int
    ) -> None:
        _make(copy, source, out, work, tags)
        os.utime(out, (stamp, stamp))

    def finish(self) -> None:
        for job in self._waiting:
            job.result()


@dataclass
class Outcome:
    """What was suggested for a group: the relative path kept, and why."""

    planned: Planned
    kept: str
    reason: str

    @property
    def right(self) -> bool:
        return self.kept == self.planned.files[0]


def _suggested(media: Path, library: Path, groups: Sequence[Planned]) -> dict[str, Outcome]:
    """Store the groups as the matcher would, and ask the library what to keep."""
    lib = Library.open(library)
    try:
        lib.add_root(media)
        lib.scan()
        records: dict[str, FileRecord] = {
            record.rel_path.as_posix(): record
            for record in FilesRepo(lib._db).iter_present(media_types=[MediaType.AUDIO])
        }
        alike = {"ber": 0.05, "offset": 0.0, "coverage": 1.0, "centre_coverage": 1.0}
        stored = [
            MatchGroup(
                MatchKind.SIMILAR_AUDIO,
                tuple(
                    MatchMember(records[rel].id, float(n), {"centre": True} if n == 0 else alike)
                    for n, rel in enumerate(planned.files)
                ),
            )
            for planned in groups
        ]
        matches = MatchesRepo(lib._db)
        matches.replace_run(MatchKind.SIMILAR_AUDIO, stored, matcher="test", matcher_version=1)
        lib.suggest(SIMILAR_AUDIO)
        rel_of = {record.id: rel for rel, record in records.items()}
        name_of = {rel: planned for planned in groups for rel in planned.files}
        found = {}
        for group in matches.iter_groups(MatchKind.SIMILAR_AUDIO):
            [(kept, why)] = [
                (rel_of[file_id], decision.reason)
                for file_id, decision in matches.decisions(group.id).items()
                if decision.choice is Choice.KEEP
            ]
            found[name_of[kept].name] = Outcome(name_of[kept], kept, why)
        return found
    finally:
        lib.close()


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Outcome]:
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("keeper-audio")
    rng = np.random.Generator(np.random.PCG64(82 + SEED))
    with ThreadPoolExecutor(6) as pool:
        maker = _Maker(base / "media", base / "work", pool)
        for number in range(ROUNDS * len(RECIPES)):
            name, best, others = RECIPES[number % len(RECIPES)]
            # From bright pop to a rather dull recording; the width as different.
            song = recording(
                SEED + number,
                6.0,
                air=float(rng.uniform(-38, -15)),
                width=float(rng.uniform(0.2, 0.6)),
            )
            source = write_pcm(base / "sources" / f"{number}.wav", song)
            maker.group(f"files {number:02} {name}", source, (best, *others), 1000 + SEED + number)
        for number, (name, (made, rate, best)) in enumerate(HONEST.items()):
            source = write_pcm(base / "sources" / f"{name}.wav", made(), rate)
            copies = (best, *_COPIES_OF_HONEST)
            maker.group(f"honest {name}", source, copies, 2000 + SEED + number)
        source = write_pcm(base / "sources" / "pair.wav", recording(77, 6.0, air=-25))
        low = mp3(96, tags=FULL_TAGS)
        maker.group("pair", source, (flac(made_of=mp3(96), tags={}), low), 3000)
        maker.finish()
    return _suggested(base / "media", base / "library", maker.groups)


# --------------------------------------------------------------------------- the tests


def _check(kind: str, found: Sequence[Outcome]) -> None:
    lost = [outcome for outcome in found if not outcome.right]
    share = 1 - len(lost) / len(found)
    print(f"\n{kind}: {len(found) - len(lost)} of {len(found)} = {share:.3f}")
    for outcome in lost:
        print(f"  lost {outcome.planned.name}: {outcome.kept}: {outcome.reason}")
    assert share >= FLOORS[kind], [outcome.planned.name for outcome in lost]


@pytest.mark.ffmpeg
@pytest.mark.slow
@requires_ffmpeg
@pytest.mark.parametrize("kind", ["files", "honest"])
def test_the_best_file_is_kept(outcomes: dict[str, Outcome], kind: str) -> None:
    found = [outcome for name, outcome in outcomes.items() if name.startswith(kind)]
    assert len(found) == (ROUNDS * len(RECIPES) if kind == "files" else len(HONEST))
    _check(kind, found)
    assert all(outcome.reason.startswith("kept: ") for outcome in found)


@pytest.mark.ffmpeg
@pytest.mark.slow
@requires_ffmpeg
def test_a_flac_beside_only_the_mp3_it_was_made_from_is_kept_and_says_where_it_ends(
    outcomes: dict[str, Outcome],
) -> None:
    """Nothing tells which of the two was first, and keeping the lossless one loses nothing."""
    pair = outcomes["pair"]
    assert pair.right
    assert pair.reason.startswith("kept: lossless (FLAC), though its sound ends at 15 kHz")


# --------------------------------------------------------------------------- numbers only

GROUPS = 400
# Classes of quality anybody would agree on: every file of a rung is better than all below it.
RUNGS: Sequence[Sequence[tuple[str, int]]] = (
    (("flac", 900), ("pcm_s16le", 1411), ("alac", 950), ("wavpack", 850)),
    (("mp3", 320), ("aac", 256), ("vorbis", 256), ("opus", 224)),
    (("mp3", 192), ("aac", 150), ("vorbis", 150), ("opus", 128)),
    (("mp3", 128), ("aac", 96), ("vorbis", 96), ("opus", 85), ("wmav2", 128)),
    (("mp3", 80), ("aac", 56), ("opus", 48), ("wmav2", 72)),
)


def _numbers(
    codec: str, kbit: int, tags: Mapping[str, str], *, rate: int = CD_RATE, channels: int = 2
) -> MediaMetadata:
    extra: dict[str, Any] = {"lossless": codec in {c for c, _ in RUNGS[0]}, "has_cover": False}
    extra |= {"sample_rate": rate, "channels": channels}
    return MediaMetadata(codec=codec, bitrate=kbit * 1000, extra=extra, **tags)


def _worse(
    rng: np.random.Generator, rung: int, best: tuple[str, int], tags: Mapping[str, str]
) -> MediaMetadata:
    """A file the best one of ``rung`` clearly beats, for one of four reasons."""
    ways = ["tags"] + ["lower"] * (rung < len(RUNGS) - 1) + ["mono", "low rate"] * (rung < 4)
    way = str(rng.choice(ways))
    if way == "lower":
        codec, kbit = RUNGS[int(rng.integers(rung + 1, len(RUNGS)))][0]
        return _numbers(codec, kbit, FULL_TAGS)
    if way == "tags":
        poor = [MADE_UP_TAGS, {}, DAMAGED_TAGS]
        return _numbers(*best, poor[int(rng.integers(0, 3))] if tags else {})
    codec, kbit = RUNGS[int(rng.integers(0, 3))][0]
    if way == "mono":
        return _numbers(codec, kbit, FULL_TAGS, channels=1)
    return _numbers(codec, min(kbit, 700), FULL_TAGS, rate=int(rng.choice([8_000, 22_050])))


def test_the_best_numbers_are_kept() -> None:
    """Metadata only, as when a file cannot be listened to. No number lies here."""
    rng = np.random.Generator(np.random.PCG64(8_2 + SEED))
    engine = default_engine(MatchKind.SIMILAR_AUDIO)
    found = []
    for number in range(GROUPS):
        rung = int(rng.integers(0, len(RUNGS)))
        best = RUNGS[rung][int(rng.integers(0, len(RUNGS[rung])))]
        metas = [_numbers(*best, SOME_TAGS)]
        metas += [_worse(rng, rung, best, SOME_TAGS) for _ in range(int(rng.integers(1, 5)))]
        files = []
        ids = rng.permutation(len(metas)) + 1
        for at, meta in enumerate(metas):
            folder, stem = _place(rng, good=at > 0)
            age = int(rng.integers(0, 10**7)) * 10**9
            files.append(
                cand(
                    int(ids[at]),
                    f"{folder}/{at}/{stem}.x",
                    meta=meta,
                    media=MediaType.AUDIO,
                    mtime_ns=BASE_MTIME_NS + (age if at else 10**16),
                )
            )
        chosen = engine.choose(files)
        names = [f"{f.metadata and f.metadata.codec} {f.id}" for f in files]
        kept = f"{chosen.keeper.metadata and chosen.keeper.metadata.codec} {chosen.keeper_id}"
        assert chosen.reasons
        found.append(Outcome(Planned(f"group {number}", names), kept, chosen.reason))
    _check("metadata", found)
