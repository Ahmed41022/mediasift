"""Generated groups of video copies with one planted best version each, without any files.

The numbers are what phones, cameras, screen recorders, chat apps, editors and converters
usually write (size, codec, bit rate, frame rate, colour, tags), with some spread. Where a file
is and what it is called is random and, more often than not, speaks against the best version: a
rule that looks at the picture must win over that.

Every group is what the matcher could have found: an original and one to four copies of it.
``GAPS`` are copies known to be taken for the original at times; they are measured apart. What
``ensure_detail_features`` would see in a file is part of the candidate, so that the rules can be
measured with it (:func:`lost_groups`) and with the metadata alone (:func:`metadata_only`).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from mediasift.core.types import MediaMetadata, MediaType
from mediasift.keeper.engine import Candidate, KeeperEngine
from mediasift.keeper.video_rules import DETAIL_SCALES, FEATURE_DETAIL, encode_detail
from tests.keeper.helpers import BASE_MTIME_NS, cand

MBIT = 1_000_000
_DAY_NS = 86_400 * 10**9

GOOD_PLACES = (
    "DCIM/Camera/IMG_{n}.mp4",
    "Pictures/2021/VID_20210101_12{n}.mp4",
    "DCIM/PXL_20210101_12{n}00.mp4",
)
BAD_PLACES = (
    "Downloads/video ({k}).mp4",
    "WhatsApp Video/VID-20210101-WA00{k}.mp4",
    "Telegram Video/old/{n} - Copy.mp4",
    "backup/disk/old phone/{n} copy.mp4",
    "Downloads/movie_edited.mp4",
)
PLAIN_PLACES = ("Videos/birthday {k}.mp4", "stuff/{n}.mp4", "Videos/2021/trip/sea {k}.mp4")


@dataclass(frozen=True)
class Clip:
    """The facts of one video file. Rates are of the picture alone, in Mbit/s."""

    size: tuple[int, int]
    rate: float
    codec: str = "h264"
    fps: float = 30.0
    vfr: bool = False
    depth: int = 8
    hdr: bool = False
    sound: float = 0.128
    seconds: float = 20.0
    camera: bool = True
    place: bool = True
    taken: datetime | None = datetime(2021, 1, 1, 12, tzinfo=UTC)
    encoder: str | None = None
    still: bool = False
    """A screen recording or slides: hardly any bits are needed, whatever the size."""
    sharp: float = 1.0
    """The share of the size that holds real detail: 0.5 after enlarging to twice the width."""

    def features(self) -> dict[str, bytes]:
        """What looking at the frames gives, as measured on generated videos."""
        seen = [0.38 if scale >= self.sharp * 0.98 else 0.75 for scale in DETAIL_SCALES]
        return {FEATURE_DETAIL: encode_detail(seen)}

    def metadata(self) -> MediaMetadata:
        extra: dict[str, Any] = {
            "rotation": 0,
            "fps": self.fps,
            "vfr": self.vfr,
            "has_audio": self.sound > 0,
            "audio_codec": "aac" if self.sound > 0 else None,
            "container": "mov",
            "video_bitrate": round(self.rate * MBIT),
            "bit_depth": self.depth,
            "hdr": self.hdr,
            "encoder": self.encoder,
        }
        return MediaMetadata(
            width=self.size[0],
            height=self.size[1],
            codec=self.codec,
            bitrate=round((self.rate + self.sound) * MBIT * 1.004),
            duration_ms=round(self.seconds * 1000),
            taken_at=self.taken,
            taken_source="container" if self.taken else None,
            camera_make="Maker" if self.camera else None,
            camera_model="Phone 9" if self.camera else None,
            gps_lat=30.04 if self.place else None,
            gps_lon=31.23 if self.place else None,
            extra=extra,
        )


@dataclass(frozen=True)
class PlantedGroup:
    """Copies of one video; ``best`` is the id of the version to keep."""

    source: str
    candidates: tuple[Candidate, ...]
    best: int
    copies: Mapping[int, str]
    """The kind of each copy, by file id."""


# --------------------------------------------------------------------------- originals

_BARE: dict[str, Any] = {"camera": False, "place": False}
UHD, FHD, HD = (3840, 2160), (1920, 1080), (1280, 720)

ORIGINALS: Mapping[str, Clip] = MappingProxyType(
    {
        "iphone hevc 1080p30": Clip(FHD, 7.8, "hevc", vfr=True),
        "iphone hevc 1080p60 hdr": Clip(FHD, 13.0, "hevc", 60, depth=10, hdr=True),
        "iphone hevc 4k30 hdr": Clip(UHD, 25.0, "hevc", depth=10, hdr=True),
        "iphone h264 1080p30": Clip(FHD, 16.5),
        "android h264 1080p30": Clip(FHD, 17.0, vfr=True),
        "android h264 1080p60": Clip(FHD, 27.0, fps=60),
        "android hevc 1080p30": Clip(FHD, 10.0, "hevc", vfr=True, camera=False),
        "android hevc 4k30": Clip(UHD, 30.0, "hevc", place=False),
        "action camera 1080p60": Clip(FHD, 45.0, fps=59.94, place=False),
        "drone 4k30, no sound": Clip(UHD, 60.0, sound=0.0),
        "old phone 720p": Clip(HD, 12.0, vfr=True),
        "old phone mpeg-4": Clip((640, 480), 2.5, "mpeg4", 25, **_BARE),
        "old camera mjpeg": Clip((640, 480), 14.0, "mjpeg", sound=0.09, **_BARE),
        "camcorder dv": Clip((720, 576), 25.0, "dvvideo", 25, sound=1.5, taken=None, **_BARE),
        "camcorder avchd": Clip(FHD, 16.0, fps=25, sound=0.256, taken=None, **_BARE),
        "phone screen": Clip((1080, 2400), 1.6, vfr=True, still=True, **_BARE),
        "desktop screen": Clip(FHD, 0.7, fps=60, still=True, taken=None, **_BARE),
        "slides": Clip(HD, 0.35, still=True, taken=None, **_BARE),
        "web 720p": Clip(HD, 2.2, taken=None, **_BARE),
        "web 1080p": Clip(FHD, 2.6, taken=None, encoder="Lavf60.16.100", **_BARE),
        "web 1080p vp9": Clip(FHD, 1.7, "vp9", taken=None, encoder="Lavf60.16.100", **_BARE),
    }
)

# --------------------------------------------------------------------------- copies

Copy = Callable[[Clip, random.Random], Clip]

_NEED: Mapping[str, float] = MappingProxyType(
    {"hevc": 0.6, "av1": 0.5, "vp9": 0.65, "mpeg4": 1.7, "mpeg2video": 2.2, "mjpeg": 5.0}
    | {"dvvideo": 5.0}
)
"""Bits each codec needs for a picture H.264 makes with one bit. Deliberately not the table of
the rules, which would test itself."""


def _worth(clip: Clip) -> float:
    """The rate H.264 would need for the picture of ``clip``."""
    return clip.rate / _NEED.get(clip.codec, 1.0)


def _pixels(size: tuple[int, int]) -> int:
    return size[0] * size[1]


def _resized(size: tuple[int, int], short_side: float) -> tuple[int, int]:
    scale = short_side / min(size)
    return round(size[0] * scale / 2) * 2, round(size[1] * scale / 2) * 2


def _stripped(clip: Clip) -> Clip:
    return replace(clip, camera=False, place=False, taken=None, encoder=None)


def _converted(clip: Clip, rng: random.Random) -> Clip:
    """What a converter leaves of the tags: the date, a new date or none, and its own mark."""
    taken = rng.choice([clip.taken, clip.taken, datetime(2023, 5, 5, tzinfo=UTC), None])
    mark = rng.choice(["Lavf60.16.100", "HandBrake 1.7.2 2024010100", None])
    return replace(clip, camera=False, place=False, taken=taken, encoder=mark)


def _content(clip: Clip) -> float:
    """How hard the picture is to compress: 1 for a camera, far less for a still screen."""
    return 0.12 if clip.still else 1.0


def chat(clip: Clip, rng: random.Random) -> Clip:
    """A chat app: 480p to 720p H.264 at 1 to 2.5 Mbit/s, 8-bit, every tag gone.

    Still pictures need less, but such encoders spend more than they have to on them, and a video
    already squeezed for the web may even get more bits than it had.
    """
    side = min(rng.choice([360, 480, 720]), min(clip.size))
    size = _resized(clip.size, side)
    full = rng.uniform(1.8, 2.8) * (_pixels(size) / _pixels(HD)) ** 0.75
    rate = min(full * _content(clip) ** 0.5, 1.2 * _worth(clip) if not clip.still else 9.9)
    out = replace(clip, size=size, rate=rate, codec="h264", fps=min(clip.fps, 30.0), vfr=False)
    sound = min(clip.sound, 0.064)
    return _stripped(replace(out, depth=8, hdr=False, sound=sound, seconds=clip.seconds + 0.02))


def compatible(clip: Clip, rng: random.Random) -> Clip:
    """An H.264 export of a phone's HEVC, 8-bit, at up to 1.5 times the bit rate."""
    out = replace(clip, codec="h264", depth=8, hdr=False, rate=clip.rate * rng.uniform(0.7, 1.5))
    return _converted(out, rng) if rng.random() < 0.6 else _stripped(out)


def squeezed(clip: Clip, rng: random.Random) -> Clip:
    """Converted to a newer codec to save room: a quarter to half of the bits."""
    codec = rng.choice(["hevc", "hevc", "av1", "vp9"])
    rate = _worth(clip) * _NEED[codec] * rng.uniform(0.35, 0.8)
    depth = 10 if codec == "hevc" and rng.random() < 0.3 else clip.depth
    return _converted(replace(clip, codec=codec, rate=rate, depth=depth, vfr=False), rng)


def lower_rate(clip: Clip, rng: random.Random) -> Clip:
    """The same size saved again in H.264 at lower quality."""
    rate = _worth(clip) * rng.uniform(0.3, 0.75)
    return _converted(replace(clip, codec="h264", rate=rate, depth=8, hdr=False), rng)


def older_codec(clip: Clip, rng: random.Random) -> Clip:
    """Converted for an old player: MPEG-4 part 2 or MPEG-2 at about the same bit rate."""
    codec = rng.choice(["mpeg4", "mpeg2video"])
    rate = _worth(clip) * rng.uniform(0.6, 1.3)
    out = replace(clip, codec=codec, rate=rate, depth=8, hdr=False, taken=None)
    return replace(out, camera=False, place=False, encoder="Lavf58.76.100")


def smaller(clip: Clip, rng: random.Random) -> Clip:
    """Scaled to a half or two thirds, sometimes with all its tags (a phone's own export)."""
    scale = rng.choice([0.5, 2 / 3])
    rate = _worth(clip) * scale * rng.uniform(0.5, 1.0)
    size = _resized(clip.size, min(clip.size) * scale)
    out = replace(clip, size=size, rate=rate, codec="h264", depth=8, hdr=False)
    return out if rng.random() < 0.4 else _converted(out, rng)


def enlarged(clip: Clip, rng: random.Random) -> Clip:
    """Blown up to 1.5 to 3 times the width at the same or a lower bit rate."""
    times = rng.choice([1.5, 2.0, 3.0])
    size = _resized(clip.size, min(clip.size) * times)
    codec = rng.choice(["h264", "h264", "h264", "hevc"])
    rate = _worth(clip) * _NEED.get(codec, 1.0) * rng.uniform(0.4, 1.0)
    out = replace(clip, size=size, codec=codec, rate=rate, depth=8, hdr=False, vfr=False)
    out = replace(out, sharp=1 / times)
    return _converted(out, rng) if rng.random() < 0.5 else _stripped(out)


def fewer_frames(clip: Clip, rng: random.Random) -> Clip:
    """Half the frames a second, at 55 to 90% of the bits."""
    rate = _worth(clip) * rng.uniform(0.55, 0.9)
    out = replace(clip, codec="h264", fps=clip.fps / 2, vfr=False, rate=rate, depth=8, hdr=False)
    return _converted(out, rng)


def repeated_frames(clip: Clip, rng: random.Random) -> Clip:
    """Twice the frames a second, none of them new, at the same or a lower bit rate."""
    rate = _worth(clip) * rng.uniform(0.5, 1.0)
    out = replace(clip, codec="h264", fps=clip.fps * 2, vfr=False, rate=rate, depth=8, hdr=False)
    return _converted(out, rng)


def silent(clip: Clip, rng: random.Random) -> Clip:
    """The sound taken out, the picture untouched."""
    out = replace(clip, sound=0.0)
    return out if rng.random() < 0.5 else _converted(out, rng)


def stripped(clip: Clip, rng: random.Random) -> Clip:
    """The same streams without any tag, as an upload to a web album gives back."""
    return _stripped(clip)


def trimmed(clip: Clip, rng: random.Random) -> Clip:
    """Up to a second cut off without encoding again; what is left may need more bits."""
    seconds = clip.seconds - rng.uniform(0.5, 1.0)
    out = replace(clip, seconds=seconds, rate=clip.rate * rng.uniform(0.93, 1.07))
    return replace(out, encoder="Lavf60.16.100", camera=False, place=False)


def bars(clip: Clip, rng: random.Random) -> Clip:
    """Black bars added to fill a wider frame of the same height, encoded again."""
    wide = (round(clip.size[0] * 4 / 3 / 2) * 2, clip.size[1])
    rate = _worth(clip) * rng.uniform(0.4, 0.9)
    return _stripped(replace(clip, size=wide, codec="h264", rate=rate, depth=8, hdr=False))


COPIES: Mapping[str, Copy] = MappingProxyType(
    {
        "chat": chat,
        "compatible": compatible,
        "squeezed": squeezed,
        "lower rate": lower_rate,
        "older codec": older_codec,
        "smaller": smaller,
        "enlarged": enlarged,
        "fewer frames": fewer_frames,
        "repeated frames": repeated_frames,
        "silent": silent,
        "stripped": stripped,
        "trimmed": trimmed,
        "bars": bars,
    }
)


def _fits(name: str, clip: Clip) -> bool:
    """False for a copy that nobody could make of ``clip``, or that would lose nothing."""
    return {
        "compatible": clip.codec == "hevc",
        "squeezed": clip.codec != "hevc" and not clip.still,
        "fewer frames": clip.fps >= 50,
        "repeated frames": clip.fps <= 30,
        "silent": clip.sound > 0,
        "stripped": clip.camera or clip.place or clip.taken is not None,
        # Nobody enlarges a 4K video, and a still screen has no "same bit rate" to compare.
        "enlarged": min(clip.size) < 2000 and not clip.still,
    }.get(name, True)


# --------------------------------------------------------------------------- what is not known


def enlarged_with_more_bits(clip: Clip, rng: random.Random) -> Clip:
    """Blown up by an editor that spends more bits on it than the original has."""
    out = enlarged(clip, rng)
    return replace(out, rate=_worth(clip) * _NEED.get(out.codec, 1.0) * rng.uniform(1.2, 3.0))


def saved_with_more_bits(clip: Clip, rng: random.Random) -> Clip:
    """Encoded again at the same size with more bits than the original."""
    out = replace(clip, codec="h264", rate=_worth(clip) * rng.uniform(1.2, 3.0))
    return _stripped(replace(out, depth=8, hdr=False))


def with_music(clip: Clip, rng: random.Random) -> Clip:
    """A silent original shared with a song on it."""
    return replace(chat(clip, rng), sound=0.128)


GAPS: Mapping[str, Copy] = MappingProxyType(
    {
        "enlarged with more bits": enlarged_with_more_bits,
        "saved with more bits": saved_with_more_bits,
        "music on a silent original": with_music,
    }
)

# --------------------------------------------------------------------------- groups


def place(
    file_id: int, meta: MediaMetadata, rng: random.Random, *, original: bool, hostile: bool = True
) -> Candidate:
    """A file somewhere: an original in a place of copies when ``hostile``, its copies often in
    a place of originals and older."""
    bad = hostile if original else rng.random() < 0.2
    good = not original and rng.random() < 0.6
    places = BAD_PLACES if bad else GOOD_PLACES if good else PLAIN_PLACES
    rel = rng.choice(places).format(n=f"{file_id % 100:02}{rng.randrange(100):02}", k=file_id % 90)
    days = rng.randrange(0, 300) * (1 if bad else -1 if good else rng.choice([-1, 1]))
    return cand(
        file_id,
        f"{file_id}/{rel}",
        meta=meta,
        size=round((meta.bitrate or 0) * (meta.duration_ms or 0) / 8000),
        mtime_ns=BASE_MTIME_NS + days * _DAY_NS,
        media=MediaType.VIDEO,
    )


def planted_group(
    rng: random.Random, names: Sequence[str], source: str | None = None
) -> PlantedGroup:
    """One original and a copy of each kind in ``names`` (skipping those that do not fit)."""
    source = source or rng.choice(sorted(ORIGINALS))
    base = ORIGINALS[source]
    spread = rng.uniform(0.85, 1.2)
    original = replace(base, rate=base.rate * spread, seconds=round(rng.uniform(8, 90), 2))
    if rng.random() < 0.3 and original.size[0] > original.size[1]:
        original = replace(original, size=(original.size[1], original.size[0]))
    makers = {**COPIES, **GAPS}
    made = [(name, makers[name](original, rng)) for name in names if _fits(name, original)]
    clips = [("original", original), *made]
    rng.shuffle(clips)
    hostile = rng.random() < 0.6
    candidates, copies, best = [], {}, 0
    for file_id, (name, clip) in enumerate(clips, start=1):
        first = name == "original"
        found = place(file_id, clip.metadata(), rng, original=first, hostile=hostile)
        candidates.append(replace(found, features=clip.features()))
        if first:
            best = file_id
        else:
            copies[file_id] = name
    return PlantedGroup(source, tuple(candidates), best, copies)


def planted_groups(count: int, seed: int) -> list[PlantedGroup]:
    """``count`` groups of one to four different copies, the same ones for the same seed."""
    rng = random.Random(seed)
    groups: list[PlantedGroup] = []
    while len(groups) < count:
        names = rng.sample(sorted(COPIES), rng.randint(1, 4))
        group = planted_group(rng, names)
        if group.copies:
            groups.append(group)
    return groups


def metadata_only(groups: Sequence[PlantedGroup]) -> list[PlantedGroup]:
    """The same groups as nobody looked at any frame."""
    return [
        replace(group, candidates=tuple(replace(c, features={}) for c in group.candidates))
        for group in groups
    ]


@dataclass(frozen=True)
class Lost:
    """A group whose planted best version was not chosen."""

    group: PlantedGroup
    chosen: int
    reason: str

    def __str__(self) -> str:
        members = "; ".join(
            f"{'*' if c.id == self.group.best else ''}{c.id}"
            f" {self.group.copies.get(c.id, 'original')} {describe(c)}"
            for c in self.group.candidates
        )
        return f"{self.group.source}: chose {self.chosen} ({self.reason}) of {members}"


def describe(candidate: Candidate) -> str:
    """The facts of a candidate in a line."""
    meta = candidate.metadata
    if meta is None:
        return "unread"
    rate = (meta.extra.get("video_bitrate") or meta.bitrate or 0) / MBIT
    tags = ["T" if meta.taken_at else "", "C" if meta.camera_make else ""]
    tags += ["P" if meta.gps_lat is not None else "", "" if meta.extra.get("has_audio") else "mute"]
    return (
        f"{meta.width}x{meta.height} {meta.codec} {rate:.2f}M {meta.extra.get('fps'):g}fps "
        f"{(meta.duration_ms or 0) / 1000:g}s {''.join(tags)}"
    )


def lost_groups(engine: KeeperEngine, groups: Sequence[PlantedGroup]) -> list[Lost]:
    """The groups in which ``engine`` does not keep the planted best version."""
    lost = []
    for group in groups:
        choice = engine.choose(group.candidates)
        if choice.keeper_id != group.best:
            lost.append(Lost(group, choice.keeper_id, choice.reason))
    return lost
