"""Everything the library can say about why a file is kept, removed or left open.

The sentences come from the real rules and the real decisions, over synthetic files. So that no
new one can be forgotten, ``source_fragments`` also reads them out of the library's source: a
sentence that no sample here makes the library say is found by the test that compares the two.
"""

from __future__ import annotations

import ast
import random
from collections.abc import Iterator, Mapping
from importlib import import_module
from pathlib import Path, PurePath
from typing import Any, NamedTuple

import mediasift
from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileStatus,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    MediaType,
    Root,
)
from mediasift.db.matches import Decision
from mediasift.hashing.sound_quality import BAND_HZ, BANDS, FEATURE_SOUND, SoundProfile
from mediasift.keeper import built_in_engine
from mediasift.keeper.engine import Candidate, KeeperEngine
from mediasift.keeper.video_rules import DETAIL_SCALES, FEATURE_DETAIL, encode_detail
from mediasift.match import decisions
from tests.keeper.helpers import cand
from tests.keeper.random_groups import random_group
from tests.keeper.test_image_rules import DETAIL_SIZE, detailed, enlarged, saved, shot
from tests.media.images import photo

LOCKED = Root(3, Path("/locked"), case_sensitive=True, read_only=True)
SWITCHED_OFF = Root(4, Path("/off"), case_sensitive=True, enabled=False)
RANKED = Root(5, Path("/Best, of all"), case_sensitive=True, prefer_rank=3)
KIND = MatchKind


class Said(NamedTuple):
    """A sentence, the file it is about and the rule (or ``decision``) it comes from."""

    text: str
    path: PurePath
    source: str


# --- files that make every rule speak -----------------------------------------------------


def _video(file_id: int, rel: str = "", **known: Any) -> Candidate:
    size = known.pop("size", (1920, 1080))
    detail = known.pop("detail", None)
    extra = {"fps": 30.0, "vfr": False, "has_audio": True, "bit_depth": 8}
    extra |= known.pop("extra", {})
    facts = {"codec": "h264", "bitrate": 8_000_000, "duration_ms": 10_000} | known
    return cand(
        file_id,
        rel or f"video{file_id}.mp4",
        meta=MediaMetadata(width=size[0], height=size[1], extra=extra, **facts),
        media=MediaType.VIDEO,
        features={}
        if detail is None
        else {FEATURE_DETAIL: encode_detail([detail] * len(DETAIL_SCALES))},
    )


def _sound(
    file_id: int, rel: str, codec: str = "mp3", wall: int | None = None, **known: Any
) -> Candidate:
    """``wall``: the Hz where listening finds the end of the sound."""
    extra = {"lossless": codec == "flac", "sample_rate": 44_100, "channels": 2}
    extra |= known.pop("extra", {})
    facts = {"bitrate": 900_000 if codec == "flac" else 320_000} | known
    end = BANDS if wall is None else round(wall / BAND_HZ)
    levels = tuple(round(-10 - band / 2) if band < end else -98 for band in range(BANDS))
    side = -98 if extra["channels"] == 1 else -15
    return cand(
        file_id,
        rel,
        meta=MediaMetadata(codec=codec, extra=extra, **facts),
        media=MediaType.AUDIO,
        features={FEATURE_SOUND: SoundProfile(levels, wall, side).to_bytes()},
    )


def _picture(file_id: int, rel: str = "", **facts: Any) -> Candidate:
    return cand(file_id, rel, meta=MediaMetadata(width=400, height=300, codec="JPEG", **facts))


def lesser_copies() -> dict[str, list[Candidate]]:
    """An original and one copy that is plainly the lesser: the reasons of ``lesser_copy``."""
    original = saved(photo(4, "detailed", DETAIL_SIZE), 92)
    return {
        "resized": [shot(1), shot(2, width=1600, facts=False)],
        "blurred": [shot(1), shot(2, sharpness=20.0)],
        "recompressed": [shot(1), shot(2, quality=70)],
        "stripped": [shot(1), shot(2, facts=False)],
        "enlarged": [detailed(1, original), detailed(2, saved(enlarged(original, 0.35), 95))],
        "raw": [shot(1, "a.nef", quality=None), shot(2)],
        "clipped": [shot(1), shot(2, clipped=0.2)],
    }


_GROUPS: Mapping[MatchKind, list[list[Candidate]]] = {
    KIND.EXACT: [
        [
            cand(1, "Camera/IMG_0001.jpg", nlink=2),
            cand(2, "a, b/Downloads/x (1).jpg"),
            cand(3, "holiday.jpg", root=RANKED),
            cand(4, "x.jpg", root=LOCKED),
            cand(5, "y.jpg", mtime_ns=10**30),  # no such date: only "older file"
        ]
    ],
    KIND.SIMILAR_IMAGE: [
        [_picture(1, "a.jpg", extra={"has_exif": True}), _picture(2, "b.jpg")],
        [cand(1, "a.PNG", meta=MediaMetadata(width=9, height=9)), _picture(2, "b.webp")],
    ],
    KIND.SIMILAR_VIDEO: [
        [_video(1, detail=0.9, size=(960, 540)), _video(2, detail=0.05, bitrate=2_000_000)],
        [_video(1, codec=""), _video(2, codec="hevc")],
        [_video(1, extra={"hdr": True}), _video(2, extra={"bit_depth": 10}), _video(3)],
        [_video(1, extra={"fps": 60.0}, bitrate=16_000_000), _video(2)],
    ],
    KIND.SIMILAR_AUDIO: [
        [_sound(1, "a.flac", "flac", 16_000), _sound(2, "b.mp3", "mp3", 16_000)],
        [_sound(1, "a.flac", "flac"), _sound(2, "b.flac", "flac", 16_000)],
        [_sound(1, "a.mp3", "mp3", 15_000), _sound(2, "b.mp3", "mp3", 20_000)],
        [_sound(1, "a.mp3"), _sound(2, "b.mp3", extra={"channels": 1})],
        [_sound(1, "a.flac", "flac", extra={"sample_rate": 96_000}), _sound(2, "b.flac", "flac")],
        [
            _sound(1, "a.mp3", artist="فيروز", title="زهرة المدائن", album="القدس", track="1/9"),
            _sound(2, "b.mp3", extra={"has_cover": True}),
            _sound(3, "c.mp3", artist="ÝíÑæÒ"),  # Arabic read in the wrong character set
        ],
    ],
    KIND.VOICE_NOTE: [
        [
            _sound(1, "PTT-20240102-WA0001.opus", "opus"),
            _sound(2, "PTT-20240102-WA0001.mp3"),
            _sound(3, "20240102_101500.mp3"),
        ]
    ],
}
_RANDOM_GROUPS = 60


def rule_reasons() -> Iterator[Said]:
    """What every rule of every kind says about each file, and what a keeper is kept for."""
    rng = random.Random(84)
    for kind in MatchKind:
        engine = built_in_engine(kind)
        groups = [*_GROUPS.get(kind, ())]
        if kind is KIND.SIMILAR_IMAGE:
            groups += lesser_copies().values()
        groups += [random_group(kind, rng) for _ in range(_RANDOM_GROUPS)]
        for group in groups:
            yield from _rules_on(engine, group)


def _rules_on(engine: KeeperEngine, group: list[Candidate]) -> Iterator[Said]:
    for rule in (*engine.hard, *(rule for rule, _ in engine.rules)):
        for candidate, score in zip(group, rule.score_group(group), strict=True):
            if score.reason:
                yield Said(score.reason, candidate.record.path, rule.name)
    choice = engine.choose(group)
    yield Said(choice.reason, choice.keeper.record.path, "keeper")


# --- groups that make every decision ------------------------------------------------------


def _heard(ber: float = 0.05, coverage: float = 1.0, centre: float = 1.0) -> dict[str, Any]:
    return {"ber": ber, "coverage": coverage, "centre_coverage": centre}


CENTRE: dict[str, Any] = {"centre": True}

_Member = tuple[Candidate, dict[str, Any]]


def _decided(kind: MatchKind, *members: _Member, keep: int | None = None) -> list[tuple[str, int]]:
    """The reasons for a group by file id; ``keep``: the file the user keeps."""
    group = MatchGroup(
        kind, tuple(MatchMember(c.id, 0.0, evidence) for c, evidence in members), id=1
    )
    own = {} if keep is None else {keep: Decision(1, keep, Choice.KEEP, DecisionSource.USER)}
    found = decisions.decide_group(group, [c for c, _ in members], own, built_in_engine(kind))
    return [(d.reason, d.file_id) for d in found or []]


def _decisions() -> Iterator[tuple[list[_Member], list[tuple[str, int]]]]:
    def case(
        kind: MatchKind, *members: _Member, keep: int | None = None
    ) -> tuple[list[_Member], list[tuple[str, int]]]:
        return list(members), _decided(kind, *members, keep=keep)

    flat: dict[str, Any] = {}
    yield case(
        KIND.EXACT,
        (cand(1, "Camera/IMG_1.jpg", inode=7), flat),
        (cand(2, "b.jpg", inode=7), flat),
        (cand(3, "c.jpg", root=LOCKED), flat),
        (cand(4, "d.jpg", root=SWITCHED_OFF), flat),
        *((cand(5 + n, status=s), flat) for n, s in enumerate(FileStatus)),
        keep=1,  # the one in the read-only folder is kept beside it
    )
    yield case(
        KIND.EXACT, (cand(1, "a, b (1), sharper.jpg"), flat), (cand(2, "Camera/x.jpg"), flat)
    )
    yield case(KIND.EXACT, (cand(1, "a.jpg"), flat), (cand(2, "b.jpg"), flat))  # a tie
    for keep in (1, 2):
        yield case(
            KIND.SIMILAR_IMAGE,
            (_picture(1, "DCIM/IMG_1234.JPG"), flat),
            (_picture(2, "DCIM/IMG_E1234.JPG"), flat),
            keep=keep,
        )
        yield case(
            KIND.SIMILAR_IMAGE,
            (cand(1, "DSC1.ARW"), flat),
            (_picture(2, "DSC1.JPG"), flat),
            keep=keep,
        )
    yield case(KIND.BURST, (_picture(1, "a.jpg"), flat), (_picture(2, "b.jpg"), flat))
    yield case(
        KIND.VIDEO_CLIP,
        (_video(1), CENTRE),
        (_video(2), {"start": 12.0, "end": 27.0}),
        (_video(3), {}),
        (_video(4), {"start": 3601.0, "end": 3700.0}),
    )
    yield case(KIND.SIMILAR_VIDEO, (_video(1), CENTRE), (_video(2), {"by": "sound"}))
    silent = {"has_audio": False}
    for kept, other in (
        (_video(1, extra=silent), _video(2)),
        (_video(1), _video(2, duration_ms=20_000)),
        (_video(1), _video(2, size=(3840, 2160), extra=silent)),
    ):
        yield case(KIND.SIMILAR_VIDEO, (kept, CENTRE), (other, flat), keep=1)
    yield case(
        KIND.SIMILAR_AUDIO,
        (_sound(1, "a.mp3"), CENTRE),
        (_sound(2, "b.mp3"), _heard(ber=0.2)),
        (_sound(3, "c.mp3"), _heard(coverage=0.8)),
        (_sound(4, "d.mp3"), _heard(centre=0.8)),
    )
    yield case(
        KIND.SIMILAR_AUDIO,
        (_sound(1, "cut.mp3"), CENTRE),
        (_sound(2, "full.mp3"), _heard(coverage=0.8)),
        keep=2,
    )
    yield case(
        KIND.SIMILAR_AUDIO,
        (_sound(1, "full.mp3"), CENTRE),
        (_sound(2, "cut.mp3"), _heard(centre=0.8)),
    )
    yield case(
        KIND.SIMILAR_AUDIO,
        (_sound(1, "a.mp3"), CENTRE),
        (_sound(2, "b.mp3"), _heard(centre=0.8)),
        (_sound(3, "c.mp3"), _heard(centre=0.8)),
        keep=2,
    )
    yield case(
        KIND.SIMILAR_AUDIO, (_sound(1, "a.mp3"), CENTRE), (_sound(2, "b.flac", "flac"), _heard()),
        keep=1,
    )  # fmt: skip
    yield case(KIND.AUDIO_TAGS, (_sound(1, "a.mp3"), CENTRE), (_sound(2, "b.mp3"), flat))


def decision_reasons() -> Iterator[Said]:
    """What the decisions say, in every branch, about each file of a group."""
    for members, reasons in _decisions():
        paths = {candidate.id: candidate.record.path for candidate, _ in members}
        for text, file_id in reasons:
            if text:
                yield Said(text, paths[file_id], "decision")
    for source in SOURCES:
        parts = source.relative_to(_LIBRARY.parent).with_suffix("").parts
        for name, text in vars(import_module(".".join(parts))).items():
            if name.endswith("_REASON"):
                yield Said(text, PurePath("a.jpg"), name)


# --- the same, read out of the source -----------------------------------------------------

_LIBRARY = Path(mediasift.__file__).parent
SOURCES = (
    *sorted((_LIBRARY / "keeper").glob("*rules.py")),
    _LIBRARY / "keeper" / "engine.py",
    _LIBRARY / "match" / "decisions.py",
)
_SPEAKING = frozenset({"reason", "score", "score_group"})
"""Functions of a rule in which even a single word is something it says."""
_NOT_SAID = (ast.Raise, ast.Compare, ast.Subscript, ast.Dict)


def source_fragments(source: str) -> set[str]:
    """The pieces of text that the functions in ``source`` can put into a reason.

    Pieces with a space, as keys and codes have none, and in a rule's own functions words too.
    """
    found: set[str] = set()
    for function in ast.walk(ast.parse(source)):
        if isinstance(function, ast.FunctionDef):
            for node in function.body:
                words = function.name in _SPEAKING
                found |= {t for t in _texts(node) if _says(t) and (words or " " in t)}
    return found


def _says(text: str) -> bool:
    return any(letter.isalpha() for letter in text) and "%" not in text


def _texts(node: ast.AST) -> Iterator[str]:
    if isinstance(node, _NOT_SAID):
        return
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
        return  # a docstring
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    for name, value in ast.iter_fields(node):
        if name == "format_spec":
            continue
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST):
                yield from _texts(child)
