"""Keeper rules for videos: the original beats its scaled down, re-encoded and cut copies.

The rules read the metadata the reader stored (``readers/video.py``), so hardly anything has to
be decoded for them. What may be removed at all is decided in ``match.decisions``, not here.

**How it works.** The files of a group show the same thing, so they are compared with each other
and never with what a good video "should" have: a still screen needs hardly any bits, and its
original must not lose for that. Most rules put the files in *steps* (:class:`StepRule`): a file
is a step below another only when it is clearly worse, and files on one step are left to the
next rule. What "clearly" means depends on how sure the numbers are (:func:`_doubt`):

- bit rates in one codec compare well: a tenth of a doubling (7%) counts;
- across codecs :data:`H264_EQUIVALENT` is only a rough guide: half a doubling;
- a copy never gains a camera or a place, so a file that has one the other lacks is likely the
  source of it, however well the other was saved: nearly a doubling more;
- a date the other lacks says the same less surely, as converters write one too: 0.4 more.

**More pixels or more frames count only as far as the bits carry them.** A larger picture, or
one with more frames a second, with no more bits than the smaller one is not better for it
(:func:`_carries`). It may be a copy blown up from the smaller file, or an honest original of a
still scene beside a copy that wasted bits. When the metadata cannot tell which,
:func:`ensure_detail_features` looks at three frames of the larger file, once, for detail finer
than the smaller one could hold, and caches what it saw as the feature ``video_detail``. Without
the feature the camera's facts decide, and without those the larger one stays, as it may hold
detail that nothing else has.
"""

from __future__ import annotations

import math
import re
import statistics
import struct
from abc import abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import numpy as np
from PIL import Image

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.core.types import (
    FileRecord,
    FileStatus,
    MatchKind,
    MediaMetadata,
    MediaType,
    RuleScore,
)
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.db.roots import RootsRepo
from mediasift.hashing.store import TRANSIENT_KINDS, FeatureSummary, ensure_features
from mediasift.jobs.context import JobContext
from mediasift.keeper.engine import Candidate, GroupRule, KeeperEngine, Rule
from mediasift.keeper.rules import ReadOnlyRule
from mediasift.keeper.values import ValueRule, bitrate_text, filled


def video_engine(
    kind: MatchKind, avoid: GroupRule, common: Sequence[tuple[GroupRule, float]]
) -> KeeperEngine:
    """The rules for videos; the docstring of ``default_engine`` says what outweighs what."""
    quality: list[GroupRule] = [
        ReadOnlyRule(),
        SoundTrackRule(),
        VideoResolutionRule(),
        FrameRateRule(),
        ColourRule(),
        BitrateRule(),
        VideoFactsRule(),
        VideoLengthRule(),
        LargerPictureRule(),
        MoreBitsRule(),
    ]
    if kind is MatchKind.VIDEO_CLIP:
        return KeeperEngine([(avoid, 12.0), *common], hard=[DurationRule(), *quality])
    return KeeperEngine([(avoid, 12.0), (DurationRule(), 4.0), *common], hard=quality)


H264_EQUIVALENT: Mapping[str, float] = MappingProxyType(
    {
        "vvc": 2.2,
        "av1": 2.0,
        "hevc": 1.7,
        "vp9": 1.5,
        "h264": 1.0,
        "vc1": 0.8,
        "wmv3": 0.8,
        "vp8": 0.8,
        "mpeg4": 0.6,
        "theora": 0.6,
        "msmpeg4v3": 0.5,
        "msmpeg4v2": 0.5,
        "wmv2": 0.5,
        "mpeg2video": 0.45,
        "h263": 0.45,
        "flv1": 0.45,
        "mpeg1video": 0.35,
        # Every frame on its own, as cameras and editors write: many bits for each picture.
        "prores": 0.25,
        "mjpeg": 0.2,
        "dvvideo": 0.2,
        "dnxhd": 0.2,
    }
)
"""What a bit of each codec is worth in bits of H.264, so that rates of different codecs compare:
HEVC at 8 Mbit/s counts as 13.6. Rough on purpose: published comparisons put HEVC at 1.5 to 2
times H.264 and the encoders in phones near the lower end, and how much an encoder is given time
to do matters as much as its codec. A codec that is not listed counts like H.264."""

_SAME_CODEC, _OTHER_CODEC, _DATE_FACT, _CAMERA_FACTS = 0.1, 0.5, 0.4, 0.9
"""How far apart two bit rates must be to tell files apart, in doublings (see :func:`_doubt`)."""
_CARRIED = 0.2
"""The least lead in bits, in doublings, that shows a larger picture or more frames are real."""
_LARGER = 0.1
"""The least lead in pixels that counts, in doublings: a few lines of padding do not."""
_MORE_FRAMES = 1.5
"""60 frames against 30 (or 50 against 25) is a different motion; 30 against 25 is not."""
_LONGER = 0.5
"""Seconds that make a video clearly longer. Less may be padding at the end."""
_CUT_NOISE = 0.3
"""How much, in doublings, the rate of a cut copy may differ from that of the whole video, as
what was cut off may have needed more or fewer bits than the rest."""

_ORDINARY_RATE = 6_200_000.0
"""H.264 bits a second that make a good 1080p30 video, a tenth of a bit for each pixel. Chat apps
and web sites stay below it, phones and cameras go well above."""
_FULL_RATE = 3.5
"""Times ``_ORDINARY_RATE`` beyond which more bits show nothing more (22 Mbit/s at 1080p30)."""

_SMALLEST = 320 * 180
"""Pixels of the smallest video worth telling an enlarged copy of; anything below counts as this
size, or a thumbnail with a few bits would pass for a rich original."""

_CAMERA_CODECS = frozenset({"dvvideo", "mjpeg"})
"""What camcorders and old photo cameras wrote. Nobody converts a video to these to share it."""

_CONVERTERS = re.compile(r"\b(?:lavf|lavc|handbrake|mencoder|x26[45])", re.IGNORECASE)
"""Programs that write a video from another one, by the name they leave in it."""

# --------------------------------------------------------------------------- facts of a file


@dataclass(frozen=True, slots=True)
class _Video:
    """What the rules know of a file in its group. Unknown values are None.

    ``worth`` is the bit rate in H.264's bits on a log scale (doublings), ``rate`` the same rate
    as the file states it. ``origin`` holds what only a camera writes: its name, the place, and
    the codecs of old cameras. ``detail`` is what :func:`measure_detail` saw, if it looked.
    """

    size: tuple[int, int] | None
    rate: int | None
    worth: float | None
    codec: str
    fps: float | None
    seconds: float | None
    origin: frozenset[str]
    detail: tuple[float, ...] | None
    meta: MediaMetadata


def _metadata(candidate: Candidate) -> MediaMetadata | None:
    """The stored metadata of a video; None for other media and for videos never read."""
    if candidate.record.media_type is not MediaType.VIDEO:
        return None
    return candidate.metadata


def _number(meta: MediaMetadata, key: str) -> float | None:
    """A positive number of ``extra``."""
    value = meta.extra.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _videos(group: Sequence[Candidate]) -> list[_Video | None]:
    """The facts of every file, in order.

    Bit rates are the picture's own when every file states it (MKV and WebM do not), and else
    the whole file's: the two must not be compared with each other.
    """
    found = [_metadata(candidate) for candidate in group]
    own = all(meta is None or _number(meta, "video_bitrate") for meta in found)
    return [
        None if meta is None else _facts(meta, own, decode_detail(c.features.get(FEATURE_DETAIL)))
        for meta, c in zip(found, group, strict=True)
    ]


def _facts(meta: MediaMetadata, own_rate: bool, detail: tuple[float, ...] | None = None) -> _Video:
    known = meta.width and meta.height and meta.width > 0 and meta.height > 0
    rate = _number(meta, "video_bitrate") if own_rate else meta.bitrate
    codec = meta.codec or ""
    worth = None if not rate or rate < 1 else math.log2(rate * H264_EQUIVALENT.get(codec, 1.0))
    fps = _number(meta, "fps")
    origin = {
        "camera": bool(meta.camera_make or meta.camera_model) or codec in _CAMERA_CODECS,
        "location": meta.gps_lat is not None and meta.gps_lon is not None,
    }
    return _Video(
        size=(meta.width or 0, meta.height or 0) if known else None,
        rate=None if worth is None or rate is None else int(rate),
        worth=worth,
        codec=codec,
        # An average says little when the rate varies: a phone's 60 in the dark is 45.
        fps=None if meta.extra.get("vfr") is not False else fps,
        seconds=None if not meta.duration_ms or meta.duration_ms <= 0 else meta.duration_ms / 1000,
        origin=frozenset(name for name, present in origin.items() if present),
        detail=detail,
        meta=meta,
    )


def _doubt(video: _Video, other: _Video) -> float:
    """How many doublings more bits than ``other`` still say nothing in favour of ``video``."""
    doubt = _SAME_CODEC if video.codec == other.codec else _OTHER_CODEC
    if other.origin - video.origin:
        return doubt + _CAMERA_FACTS
    if other.meta.taken_at and not video.meta.taken_at and not _converted(other):
        return doubt + _DATE_FACT
    return doubt


def _larger(video: _Video, other: _Video) -> bool:
    """More pixels both across and down.

    Black bars, a crop and a quarter turn change only one of the two (or trade them), and the
    picture that both files share is then no larger in either.
    """
    if video.size is None or other.size is None:
        return False
    across, down = video.size[0] / other.size[0], video.size[1] / other.size[1]
    return 2 * math.log2(min(across, down)) > _LARGER


def _useful(video: _Video) -> tuple[float, float] | None:
    """The rates between which bits make a good picture of this size, on the scale of ``worth``.

    What a picture needs grows more slowly than its pixels and its frames.
    """
    if video.size is None:
        return None
    pixels = max(video.size[0] * video.size[1], _SMALLEST) / (1920 * 1080)
    ordinary = math.log2(_ORDINARY_RATE) + 0.75 * math.log2(pixels)
    ordinary += 0.5 * math.log2((_number(video.meta, "fps") or 30.0) / 30.0)
    return ordinary, ordinary + math.log2(_FULL_RATE)


def _lead(video: _Video, other: _Video) -> float | None:
    """How many doublings more bits ``video`` has than ``other`` can make use of."""
    useful = _useful(other)
    if video.worth is None or other.worth is None:
        return None
    return video.worth - (other.worth if useful is None else min(other.worth, useful[1]))


def _carries(video: _Video, other: _Video) -> bool:
    """Whether ``video`` has the bits to show more than ``other`` does; True when unknown."""
    lead = _lead(video, other)
    return lead is None or lead >= max(_CARRIED, _doubt(video, other))


def _in_doubt(video: _Video, other: _Video) -> bool:
    """``video`` is larger without the bits to show for it, and no camera or place says that it is
    the original all the same."""
    return _larger(video, other) and not _carries(video, other) and not video.origin - other.origin


def _shows_more(video: _Video, other: _Video) -> bool | None:
    """Whether the larger ``video`` was seen to hold detail that the size of ``other`` cannot.

    None when nobody looked, or what was seen is neither clear detail nor clearly none.
    """
    if video.detail is None or video.size is None or other.size is None:
        return None
    ratio = max(other.size[0] / video.size[0], other.size[1] / video.size[1])
    seen = next(
        (d for s, d in zip(DETAIL_SCALES, video.detail, strict=True) if s >= ratio * 0.98), None
    )
    if seen is None or _NO_DETAIL <= seen < _REAL_DETAIL:
        return None
    return seen >= _REAL_DETAIL


def _blown_up(video: _Video, other: _Video) -> bool:
    """``video`` is ``other`` made larger, by its frames or as far as metadata can tell.

    By metadata: it has no more bits, ``other`` has more than any app that makes small copies
    gives them, and it is not the only one with a date.
    """
    if not _in_doubt(video, other):
        return False
    seen = _shows_more(video, other)
    if seen is not None:
        return not seen
    lead, useful = _lead(video, other), _useful(other)
    if lead is None or useful is None or other.worth is None:
        return False
    if video.meta.taken_at and not other.meta.taken_at and not other.origin:
        return False
    margin = _CARRIED if video.codec == other.codec else -_CUT_NOISE
    return other.worth >= useful[0] and lead <= margin


# --------------------------------------------------------------------------- looking at frames

FEATURE_DETAIL = "video_detail"
DETAIL_VERSION = 1
STAGE_DETAIL = "video detail"

DETAIL_SCALES = (1 / 4, 1 / 3, 4 / 9, 1 / 2, 2 / 3, 3 / 4)
"""Sizes, as shares of a video's own, that its frames are compared with: the usual steps between
360p, 480p, 720p, 1080p and 4K."""
_NO_DETAIL, _REAL_DETAIL = 0.5, 0.6
"""What :func:`measure_detail` gives for enlarged and for real pictures. Generated videos enlarged
1.5 to 3 times (bilinear, bicubic, Lanczos) gave at most 0.43 at the size they came from; their
originals, also squeezed to a third of the bits, 0.59 and more, mostly over 0.7."""
_DETAIL_TIMES = (0.2, 0.5, 0.8)
_DETAIL_CROP = (1920, 1080)
"""The middle of the frame that is measured: enough to judge by, and quick for 4K."""
_ROUNDING = 0.33
"""Grey levels that whole numbers alone lose at every scale: not detail, so taken off."""
_FLAT = 0.3
"""Grey levels below which there is nothing in a frame to measure (black, a plain wall)."""


def measure_detail(frame: Image.Image) -> tuple[float, ...] | None:
    """How much a frame holds that a smaller one could not, for each of ``DETAIL_SCALES``.

    The frame is reduced to a scale and enlarged again: what is lost is the detail only the full
    size can hold. It is given as a share of what is lost at half that scale, so that soft,
    contrasty and dark videos compare. Of a real picture about as much is lost at each step; of
    an enlarged one hardly anything until the size it was enlarged from. None for a flat frame.
    """
    grey = frame.convert("F")
    width, height = grey.size
    wide, high = min(width, _DETAIL_CROP[0]), min(height, _DETAIL_CROP[1])
    left, top = (width - wide) // 2, (height - high) // 2
    grey = grey.crop((left, top, left + wide, top + high))
    if min(grey.size) < 32:
        return None
    lost = {s: _lost(grey, s) for s in {*DETAIL_SCALES, *(s / 2 for s in DETAIL_SCALES)}}
    if min(lost[s / 2] for s in DETAIL_SCALES) < _FLAT:
        return None
    return tuple(lost[s] / lost[s / 2] for s in DETAIL_SCALES)


def _lost(grey: Image.Image, scale: float) -> float:
    """What reducing a picture to ``scale`` loses, in grey levels (root mean square)."""
    small = (max(1, round(grey.width * scale)), max(1, round(grey.height * scale)))
    back = grey.resize(small, Image.Resampling.LANCZOS).resize(grey.size, Image.Resampling.BICUBIC)
    # The filters have no neighbours to look at along the edge.
    difference = (np.asarray(grey) - np.asarray(back))[2:-2, 2:-2]
    power = float(np.mean(np.square(difference, dtype=np.float64)))
    return math.sqrt(max(0.0, power - _ROUNDING**2))


def encode_detail(values: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(DETAIL_SCALES)}d", *values)


def decode_detail(value: bytes | None) -> tuple[float, ...] | None:
    if value is None or len(value) != 8 * len(DETAIL_SCALES):
        return None
    found = struct.unpack(f"<{len(DETAIL_SCALES)}d", value)
    return found if all(math.isfinite(number) for number in found) else None


def look_at_detail(path: Path) -> dict[str, bytes]:
    """The feature of one video: the median of :func:`measure_detail` over a few frames.

    When the frames are too plain to judge, or cannot be decoded, the value says so
    (:func:`decode_detail` reads it as unknown), so that nobody looks again until the file changes.
    Problems that may pass, such as a locked file, are raised.
    """
    try:
        found = _look(path)
    except ReaderError as error:
        if error.kind in TRANSIENT_KINDS:
            raise
        found = []
    if not found:
        return {FEATURE_DETAIL: encode_detail([math.nan] * len(DETAIL_SCALES))}
    middle = [statistics.median(values) for values in zip(*found, strict=True)]
    return {FEATURE_DETAIL: encode_detail(middle)}


def _look(path: Path) -> list[tuple[float, ...]]:
    """What the frames that can be judged show."""
    info = ffmpeg.probe(path)
    if info.video is None:
        raise ReaderError("the file has no video stream", kind="corrupt")
    side = max(info.video.width or 1, info.video.height or 1)
    found = []
    for share in _DETAIL_TIMES:
        at = share * (info.duration or 0.0)
        width, height, rgb = ffmpeg.frame_rgb(path, at, side, info=info)
        seen = measure_detail(Image.frombytes("RGB", (width, height), rgb))
        if seen is not None:
            found.append(seen)
    return found


def needs_a_look(group: Sequence[Candidate]) -> list[Candidate]:
    """The videos of a group whose size the metadata cannot judge; most groups have none."""
    videos = _videos(group)
    return [
        candidate
        for candidate, video in zip(group, videos, strict=True)
        if video is not None
        and video.detail is None
        and any(other is not None and _in_doubt(video, other) for other in videos)
    ]


def ensure_detail_features(
    db: Database, job: JobContext, groups: Iterable[Sequence[int]], *, workers: int = 0
) -> FeatureSummary:
    """Look at the videos of these groups (file ids) whose larger size is in doubt, once each.

    Call it before suggesting keepers, after the metadata is read. Three frames of such a file
    are decoded; every other file costs nothing. Without ffmpeg nothing is measured.
    """
    if not ffmpeg.available():
        return FeatureSummary()
    roots = {root.id: root for root in RootsRepo(db).list(enabled_only=True)}
    wanted: dict[int, FileRecord] = {}
    for ids in groups:
        records = FilesRepo(db).get_many(ids)
        metadata = MetadataRepo(db).get_many(ids)
        group = [
            Candidate(record, metadata.get(file_id), roots[record.root_id])
            for file_id, record in records.items()
            if record.status is FileStatus.PRESENT and record.root_id in roots
        ]
        wanted |= {candidate.id: candidate.record for candidate in needs_a_look(group)}
    versions = {FEATURE_DETAIL: DETAIL_VERSION}
    known = FeaturesRepo(db).get_many(wanted, FEATURE_DETAIL, DETAIL_VERSION)
    lacking = [record for file_id, record in wanted.items() if file_id not in known]
    with job.stage(STAGE_DETAIL, len(lacking)) as stage:
        if not lacking:
            return FeatureSummary()
        return ensure_features(
            db,
            lacking,
            lambda record: look_at_detail(record.path),
            versions,
            job=job,
            stage=stage,
            workers=workers,
            hdd_workers=0,  # little is read of each file, and decoding it takes longer
        )


# --------------------------------------------------------------------------- steps


class StepRule(Rule):
    """Puts the files on steps: a file is below another only when it is clearly worse.

    The strongest file and every one it does not clearly beat share the first step, the
    strongest of the rest starts the next, and so on. Comparing with the head of a step, and
    not each file with its neighbour, keeps small differences from adding up.
    """

    @abstractmethod
    def strength(self, video: _Video) -> float | None:
        """What the files are ordered by, or None when it is unknown."""

    @abstractmethod
    def beats(self, video: _Video, other: _Video) -> bool:
        """Whether ``video``, the stronger one, is clearly better than ``other``."""

    @abstractmethod
    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        """What speaks for the file, in plain words."""

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        index = next(i for i, other in enumerate(group) if other.id == candidate.id)
        return self.score_group(group)[index]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        videos = _videos(group)
        return [
            RuleScore(value, "" if known is None or video is None else self.reason(video, videos))
            for value, known, video in self._filled(videos, self.steps(videos))
        ]

    @staticmethod
    def _filled(
        videos: Sequence[_Video | None], steps: Sequence[float | None]
    ) -> list[tuple[float, float | None, _Video | None]]:
        return list(zip(filled(steps), steps, videos, strict=True))

    def steps(self, videos: Sequence[_Video | None]) -> list[float | None]:
        """0 for the best files, then -1, -2... None where nothing is known."""
        return _steps(videos, self.strength, self.beats)


def _steps(
    videos: Sequence[_Video | None],
    strength: Callable[[_Video], float | None],
    beats: Callable[[_Video, _Video], bool],
) -> list[float | None]:
    known = {
        i: (video, value)
        for i, video in enumerate(videos)
        if video is not None and (value := strength(video)) is not None
    }
    steps: list[float | None] = [None] * len(videos)
    left = sorted(known, key=lambda i: -known[i][1])
    step = 0.0
    while left:
        head = known[left[0]][0]
        below = [i for i in left[1:] if beats(head, known[i][0])]
        for i in left:
            if i not in below:
                steps[i] = step
        left, step = below, step - 1.0
    return steps


class VideoResolutionRule(StepRule):
    """More pixels: the original beats copies scaled down for sharing.

    Only where the bits carry them (:func:`_carries`) or the detail was seen. A copy that was
    clearly blown up (:func:`_blown_up`) comes right below the file it holds no more than.
    """

    name = "video_resolution"
    features = MappingProxyType({FEATURE_DETAIL: DETAIL_VERSION})

    def strength(self, video: _Video) -> float | None:
        return None if video.size is None else math.log2(video.size[0] * video.size[1])

    def beats(self, video: _Video, other: _Video) -> bool:
        if not _larger(video, other):
            return False
        return _carries(video, other) or _shows_more(video, other) is True

    def steps(self, videos: Sequence[_Video | None]) -> list[float | None]:
        sources = {i: self._sources(video, videos) for i, video in enumerate(videos)}
        steps = super().steps([None if sources[i] else v for i, v in enumerate(videos)])
        blown_up = [(self.strength(v) or 0.0, i) for i, v in enumerate(videos) if v and sources[i]]
        for _, i in sorted(blown_up):  # smallest first: a source may be blown up itself
            steps[i] = min(steps[n] or 0.0 for n in sources[i]) - 0.5
        return steps

    @staticmethod
    def _sources(video: _Video | None, videos: Sequence[_Video | None]) -> list[int]:
        """The files that ``video`` is a blown-up copy of."""
        if video is None:
            return []
        return [i for i, v in enumerate(videos) if v is not None and _blown_up(video, v)]

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        shown = _size_text(video)
        if any(other is not None and _blown_up(other, video) for other in group):
            return f"real detail at {shown}: the larger copy shows no more"
        return f"higher resolution ({shown})"


def _size_text(video: _Video) -> str:
    assert video.size is not None
    return f"{video.size[0]}×{video.size[1]}"


class LargerPictureRule(StepRule):
    """More pixels whether or not the bits carry them, when nothing else tells files apart."""

    name = "larger_picture"

    def strength(self, video: _Video) -> float | None:
        return None if video.size is None else math.log2(video.size[0] * video.size[1])

    def beats(self, video: _Video, other: _Video) -> bool:
        return _larger(video, other)

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        return f"higher resolution ({_size_text(video)})"


class FrameRateRule(StepRule):
    """Twice the frames a second: a copy made at half the rate lost half of the motion.

    Only where the bits carry them, as repeated frames add nothing. A file whose rate varies is
    on the first step, neither praised nor blamed: its average may be anything.
    """

    name = "frame_rate"

    def strength(self, video: _Video) -> float | None:
        return video.fps

    def beats(self, video: _Video, other: _Video) -> bool:
        if video.fps is None or other.fps is None or video.fps < _MORE_FRAMES * other.fps:
            return False
        return _carries(video, other)

    def steps(self, videos: Sequence[_Video | None]) -> list[float | None]:
        found = super().steps(videos)
        return [
            0.0 if step is None and video is not None else step
            for step, video in zip(found, videos, strict=True)
        ]

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        return "" if video.fps is None else f"smoother motion ({video.fps:.0f} frames a second)"


class ColourRule(StepRule):
    """HDR colour, then 10-bit colour: a copy for older screens lost it, and it never comes back.

    A converter can also write 10 bits from an 8-bit video, so those count only in a file that
    has the bits to be the better one. HDR is not made up, and only counts for nothing in a file
    squeezed to less than a quarter of the other.
    """

    name = "colour"

    def strength(self, video: _Video) -> float | None:
        depth = _number(video.meta, "bit_depth")
        if video.meta.extra.get("hdr") is True:
            return 2.0
        return None if depth is None else float(depth > 8)

    def beats(self, video: _Video, other: _Video) -> bool:
        if (self.strength(video) or 0.0) <= (self.strength(other) or 0.0):
            return False
        if self.strength(video) == 2.0:
            lead = _lead(video, other)
            return lead is None or lead > -2.0
        return _carries(video, other)

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        level = self.strength(video)
        return "HDR colour" if level == 2.0 else "10-bit colour" if level else ""


class BitrateRule(StepRule):
    """Clearly more bits a second: a re-encoded copy is squeezed harder than its original.

    The picture's own rate where every file states it, made comparable by ``H264_EQUIVALENT``. A
    re-mux into another container, which changes only the overhead, does not count. Nor do the
    bits of a smaller picture beside a larger one: those were for ``VideoResolutionRule``, and
    it could not tell.
    """

    name = "bitrate"

    def strength(self, video: _Video) -> float | None:
        return video.worth

    def beats(self, video: _Video, other: _Video) -> bool:
        if video.worth is None or other.worth is None or _larger(other, video):
            return False
        doubt = _doubt(video, other)
        if video.seconds and other.seconds and other.seconds - video.seconds >= _LONGER:
            doubt = max(doubt, _CUT_NOISE)
        return video.worth - other.worth > doubt

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        return _rate_reason(video, group)


def _rate_reason(video: _Video, group: Sequence[_Video | None]) -> str:
    """The bit rate, and the codec where a lower number may be the better one."""
    shown = bitrate_text(video.rate or 0)
    if len({other.codec for other in group if other is not None}) > 1:
        return f"better picture quality ({video_codec_text(video.codec)}, {shown})"
    return f"higher bit rate ({shown})"


class MoreBitsRule(StepRule):
    """The higher rate by the table alone, when nothing else tells files apart."""

    name = "more_bits"

    def strength(self, video: _Video) -> float | None:
        return video.worth

    def beats(self, video: _Video, other: _Video) -> bool:
        if video.worth is None or other.worth is None:
            return False
        return video.worth - other.worth > _SAME_CODEC

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        return _rate_reason(video, group)


_CODEC_NAMES: Mapping[str, str] = MappingProxyType(
    {"h264": "H.264", "hevc": "HEVC", "mpeg4": "MPEG-4", "mpeg2video": "MPEG-2"}
    | {"mpeg1video": "MPEG-1", "mjpeg": "Motion JPEG", "dvvideo": "DV", "prores": "ProRes"}
    | {"wmv2": "WMV", "wmv3": "WMV", "theora": "Theora", "flv1": "Flash video", "h263": "H.263"}
)


def video_codec_text(codec: str) -> str:
    """A video codec as people know it: ``H.264``, ``HEVC``, ``Motion JPEG``."""
    return _CODEC_NAMES.get(codec, codec.upper() or "unknown codec")


class VideoLengthRule(StepRule):
    """Clearly longer: a cut copy lost the rest. Less than half a second may be padding."""

    name = "video_length"

    def strength(self, video: _Video) -> float | None:
        return video.seconds

    def beats(self, video: _Video, other: _Video) -> bool:
        return (video.seconds or 0.0) - (other.seconds or 0.0) >= _LONGER

    def reason(self, video: _Video, group: Sequence[_Video | None]) -> str:
        return f"longer ({video.seconds or 0.0:.1f} s)"


# --------------------------------------------------------------------------- what copies lose


class SoundTrackRule(Rule):
    """A copy without the sound lost something no picture quality makes up for.

    Except a camera's own silent recording (a drone, a time-lapse) beside a small copy of it
    with music: with a camera or a place that no file with sound has, and a clearly better
    picture than each of them, it is the original, and the sound was added.
    """

    name = "sound_track"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        index = next(i for i, other in enumerate(group) if other.id == candidate.id)
        return self.score_group(group)[index]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        videos = _videos(group)
        with_sound = [v for v in videos if v is not None and v.meta.extra.get("has_audio") is True]
        values = [self._value(video, with_sound) for video in videos]
        return [
            RuleScore(value, "has sound" if known and video in with_sound else "")
            for value, known, video in zip(filled(values), values, videos, strict=True)
        ]

    @staticmethod
    def _value(video: _Video | None, with_sound: Sequence[_Video]) -> float | None:
        if video is None or not isinstance(video.meta.extra.get("has_audio"), bool):
            return None
        if video.meta.extra["has_audio"]:
            return 1.0
        return float(bool(with_sound) and all(_recorded_silent(video, v) for v in with_sound))


def _recorded_silent(video: _Video, other: _Video) -> bool:
    """``video`` is the silent original of ``other``, which has sound."""
    if not video.origin - other.origin or other.origin:
        return False
    better = BitrateRule().beats(video, other) and not _larger(other, video)
    return better and (_larger(video, other) or _lead_over(video, other) >= _CAMERA_FACTS)


def _lead_over(video: _Video, other: _Video) -> float:
    return (video.worth or 0.0) - (other.worth or 0.0)


_ONE_DAY = timedelta(days=1)


class VideoFactsRule(Rule):
    """Copies made by chat apps, editors and web sites lose the camera's facts.

    Counted: the camera, the place, and the time it was taken. A converter may write the day of
    the conversion instead, so a time counts for less than the others, only when no file of the
    group has one more than a day earlier, and not when only a file that names a converter has it.
    """

    name = "video_facts"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        index = next(i for i, other in enumerate(group) if other.id == candidate.id)
        return self.score_group(group)[index]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        videos = _videos(group)
        times = [None if video is None else _taken(video) for video in videos]
        facts = [
            None if video is None else self._present(video, times[i], times[:i] + times[i + 1 :])
            for i, video in enumerate(videos)
        ]
        counts = [
            None if names is None or video is None else float(len(names) + len(video.origin))
            for names, video in zip(facts, videos, strict=True)
        ]
        return [
            RuleScore(value, f"more complete metadata ({', '.join(names)})" if names else "")
            for value, names in zip(filled(counts), facts, strict=True)
        ]

    @staticmethod
    def _present(
        video: _Video, taken: datetime | None, others: Sequence[datetime | None]
    ) -> list[str]:
        dates = [other for other in others if other is not None]
        dated = taken is not None and all(taken - other <= _ONE_DAY for other in dates)
        if dated and _converted(video):
            dated = any(taken is not None and other - taken <= _ONE_DAY for other in dates)
        return [*(["date"] if dated else []), *sorted(video.origin)]


def _taken(video: _Video) -> datetime | None:
    """The time taken without its offset: times that differ by a time zone are the same day."""
    taken = video.meta.taken_at
    return None if taken is None else taken.replace(tzinfo=None)


def _converted(video: _Video) -> bool:
    encoder = video.meta.extra.get("encoder")
    return isinstance(encoder, str) and _CONVERTERS.search(encoder) is not None


class DurationRule(ValueRule):
    """Longer: a copy a few frames shorter was trimmed or cut at a keyframe, and the original
    has them all. Counted in tenths of a second, about three frames."""

    name = "duration"

    def value(self, candidate: Candidate) -> float | None:
        meta = _metadata(candidate)
        if meta is None or meta.duration_ms is None or meta.duration_ms <= 0:
            return None
        return float(round(meta.duration_ms / 100))

    def reason(self, candidate: Candidate, value: float) -> str:
        return f"longer ({value / 10:.1f} s)"
