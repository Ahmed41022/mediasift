"""Near-duplicate pictures: resized, recompressed, lightly edited or screenshotted copies.

The pipeline:

1. Perceptual features of every present image are computed where they are lacking
   (:func:`hashing.images.ensure_image_features`), so a second run only looks at new files.
2. They are loaded into NumPy arrays: about 100 bytes a picture.
3. Candidate pairs come from a :class:`HashIndex` over the pHash, at a radius a little wider
   than the threshold (``CANDIDATE_SLACK``), so a pair whose pHash alone is slightly off can
   still be confirmed by the other hashes.
4. A pair is confirmed by a vote: at least two of dHash, pHash and wHash within the
   threshold, and colour signatures within a cut-off that grows with it. Measured on generated
   variants (see ``hashing/perceptual.py``): every variant is within 8 bits on all three and
   0.38 on colour, unrelated pictures at least 18 bits and 1.13 apart.
5. Groups are stars, so that similarity does not chain (see :func:`star_groups`).

Low-detail pictures (flat frames, faint gradients) are left out: their hashes are noise.
Their exact copies are still found by the exact matcher.

Pairs of identical files (equal full hashes, as the exact matcher stores them) are not
counted as similar: they are the exact matcher's groups, and a similar group made of two
copies would offer the same removal twice. They are left out before their colours are compared,
as a file with thousands of copies has millions of such pairs. Copies can still end up in one
similar group through a third picture both look like; ``include_exact=True`` counts them as
well. Files whose full hash was never computed (the exact matcher has not run) are not
recognised.

The pmeta ``full_phash`` is not used for grouping: confirming a pair needs dHash and wHash of
the same area too, and only the trimmed area has those. Trimming is what lets a screenshot
of a photo match the photo; two copies trimmed differently match when what is left agrees.
"""

from __future__ import annotations

import heapq
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import MatchGroup, MatchKind, MatchMember, MediaType
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.matches import MatchesRepo, MatchRun
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.hashing.images import ImageFeatureSummary, ReaderLookup, ensure_image_features
from mediasift.hashing.perceptual import (
    CHROMA_SCALE,
    COLOUR_GRID,
    FEATURE_AHASH,
    FEATURE_COLOUR,
    FEATURE_DHASH,
    FEATURE_PHASH,
    FEATURE_PMETA,
    FEATURE_WHASH,
    GRAY_CHROMA,
    LUMA_FLOOR,
    PERCEPTUAL_VERSION,
    PerceptualMeta,
    to_uint64_array,
)
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.match.index import HashIndex
from mediasift.readers.registry import reader_for as default_reader_for

log = logging.getLogger(__name__)

STAGE_LOAD = "loading image features"
STAGE_COMPARE = "comparing images"
STAGE_GROUPS = "grouping"

PRESETS: Mapping[str, int] = {"strict": 6, "normal": 10, "loose": 14}
"""Named thresholds. ``normal`` is the default of ``Settings.similar.threshold``."""

MAX_THRESHOLD = 32
CANDIDATE_SLACK = 4
"""Extra pHash bits searched beyond the threshold, for pairs the other two hashes confirm."""
COLOUR_BASE = 0.2
COLOUR_PER_BIT = 0.03
"""Colour cut-off: ``COLOUR_BASE + COLOUR_PER_BIT * threshold``, so 0.38 at strict (the
largest variant measured), 0.5 at normal and 0.62 at loose; unrelated pictures are 1.13
or more apart."""
MEMBER_SLACK = 1.5
"""Members of a group must also be within ``MEMBER_SLACK`` times the threshold of each other
on two hashes: two copies of one picture are, the two ends of a chain are not."""
CONFIDENCE_BITS = 32.0
"""Mean hash distance at which confidence reaches 0: what unrelated pictures average."""

_Rows = NDArray[np.intp]


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Cut-offs derived from one threshold in bits (0 to 32)."""

    bits: int
    candidate_bits: int
    colour: float
    member_bits: int

    @classmethod
    def of(cls, threshold: int | str) -> Thresholds:
        """From a number of bits or a preset name."""
        if isinstance(threshold, str):
            if threshold not in PRESETS:
                raise ValueError(f"unknown preset {threshold!r}: use one of {', '.join(PRESETS)}")
            threshold = PRESETS[threshold]
        if not 0 <= threshold <= MAX_THRESHOLD:
            raise ValueError(f"the threshold is between 0 and {MAX_THRESHOLD}, not {threshold}")
        return cls(
            bits=threshold,
            candidate_bits=min(64, threshold + CANDIDATE_SLACK),
            colour=COLOUR_BASE + COLOUR_PER_BIT * threshold,
            member_bits=int(threshold * MEMBER_SLACK),
        )


# --------------------------------------------------------------------------- features


@dataclass(frozen=True, slots=True)
class ImageFeatures:
    """Perceptual features of the present images of enabled roots, one row each, by file id."""

    ids: NDArray[np.int64]
    ahash: NDArray[np.uint64]
    dhash: NDArray[np.uint64]
    phash: NDArray[np.uint64]
    whash: NDArray[np.uint64]
    colour: NDArray[np.uint8]  # (rows, 48)
    trimmed: NDArray[np.bool_]
    low_detail: NDArray[np.bool_]

    def __len__(self) -> int:
        return len(self.ids)

    def colour_of(self, row: int) -> bytes:
        return bytes(self.colour[row].tobytes())

    def colour_distances(self, a: _Rows, b: _Rows) -> NDArray[np.float64]:
        """:func:`perceptual.colour_distance` of row pairs, the very same numbers.

        One pair at a time it was most of the time of a search: pictures of one place have
        hashes that are close by the thousands.
        """
        luma_a, chroma_a = _colour_planes(self.colour[a])
        luma_b, chroma_b = _colour_planes(self.colour[b])
        found = np.sqrt(np.mean((luma_a - luma_b) ** 2, axis=1))
        strongest = np.minimum(np.abs(chroma_a).max(axis=(1, 2)), np.abs(chroma_b).max(axis=(1, 2)))
        apart = chroma_a - chroma_b
        chroma = np.sqrt(apart[:, 0] ** 2 + apart[:, 1] ** 2).mean(axis=1) / CHROMA_SCALE
        distances: NDArray[np.float64] = np.where(strongest <= GRAY_CHROMA, found, found + chroma)
        return distances

    def hash_distances(self, a: _Rows, b: _Rows) -> NDArray[np.uint8]:
        """dHash, pHash and wHash distances of row pairs, shape (3, pairs)."""
        return np.stack(
            [np.bitwise_count(h[a] ^ h[b]) for h in (self.dhash, self.phash, self.whash)]
        )


def _colour_planes(colour: NDArray[np.uint8]) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Of every colour signature: the brightness grid with mean 0 and spread 1, and the two
    colour grids, as offsets from grey."""
    cells = COLOUR_GRID * COLOUR_GRID
    planes = colour.astype(np.float64).reshape(-1, 3, cells)
    luma = planes[:, 0]
    spread = np.maximum(luma.std(axis=1, keepdims=True), LUMA_FLOOR)
    return (luma - luma.mean(axis=1, keepdims=True)) / spread, planes[:, 1:] - 128.0


def load_image_features(db: Database, job: JobContext) -> ImageFeatures:
    """Read the stored features into arrays; pictures lacking any of them are left out."""
    names = (
        FEATURE_PMETA,
        FEATURE_AHASH,
        FEATURE_DHASH,
        FEATURE_PHASH,
        FEATURE_WHASH,
        FEATURE_COLOUR,
    )
    rows = FeaturesRepo(db).iter_together(names, PERCEPTUAL_VERSION, [MediaType.IMAGE])
    ids: list[int] = []
    metas: list[tuple[bool, bool]] = []
    # One run of bytes for each feature: a list of a value for each picture takes ten times more.
    columns = [bytearray() for _ in names[1:]]
    with job.stage(STAGE_LOAD) as stage:
        for file_id, (pmeta, *values) in rows:
            job.raise_if_cancelled()
            meta = PerceptualMeta.from_bytes(pmeta)
            ids.append(file_id)
            metas.append((meta.trimmed, meta.low_detail))
            for column, value in zip(columns, values, strict=True):
                column += value
        ahash, dhash, phash, whash = (to_uint64_array([bytes(c)]) for c in columns[:4])
        flags = np.array(metas, dtype=np.bool_).reshape(-1, 2)
        features = ImageFeatures(
            ids=np.array(ids, dtype=np.int64),
            ahash=ahash,
            dhash=dhash,
            phash=phash,
            whash=whash,
            colour=np.frombuffer(bytes(columns[4]), dtype=np.uint8).reshape(len(ids), -1),
            trimmed=flags[:, 0],
            low_detail=flags[:, 1],
        )
        stage.advance(len(features))
    return features


# --------------------------------------------------------------------------- grouping


@dataclass(frozen=True, slots=True)
class Star:
    """A group as :func:`star_groups` makes it: a centre and members with their distances."""

    centre: int
    members: tuple[tuple[int, float], ...]


def star_groups(
    edges: Mapping[int, Mapping[int, float]],
    compatible: Callable[[int, int], bool] = lambda a, b: True,
    cancel: CancelToken | None = None,
) -> list[Star]:
    """Greedy star clustering of a graph of confirmed pairs, so that similarity cannot chain.

    The node with the most ungrouped neighbours (ties: smallest summed distance to them, then
    smallest node) becomes a centre; its ungrouped neighbours join it, closest first, when
    ``compatible`` with every member already in. Repeat until no node has an ungrouped
    neighbour. Every member is confirmed against the centre, and a long chain of small steps
    never becomes one group. ``edges`` must be symmetric. ``cancel`` is asked for every
    node and every neighbour.
    """
    asked = cancel if cancel is not None else CancelToken()
    grouped: set[int] = set()

    def key(node: int) -> tuple[int, float, int]:
        free = [d for other, d in edges[node].items() if other not in grouped]
        return -len(free), sum(free), node

    heap = [key(node) for node in edges if edges[node]]
    heapq.heapify(heap)
    stars: list[Star] = []
    while heap:
        asked.raise_if_cancelled()
        entry = heapq.heappop(heap)
        node = entry[2]
        if node in grouped:
            continue
        current = key(node)
        if current != entry:  # neighbours were grouped since: queue it again as it is now
            if current[0] < 0:
                heapq.heappush(heap, current)
            continue
        neighbours = sorted(
            ((d, other) for other, d in edges[node].items() if other not in grouped)
        )
        members: list[tuple[int, float]] = []
        for distance, other in neighbours:
            asked.raise_if_cancelled()
            if all(compatible(other, member) for member, _ in members):
                members.append((other, distance))
        grouped.add(node)
        grouped.update(member for member, _ in members)
        stars.append(Star(node, tuple(members)))
    return stars


# --------------------------------------------------------------------------- matcher


@dataclass(frozen=True, slots=True)
class SimilarResult:
    """Counts of a finished run. The groups themselves are in the library."""

    run: MatchRun
    groups: int
    reclaimable_bytes: int
    images: int
    low_detail: int
    candidates: int
    confirmed: int
    features: ImageFeatureSummary = field(default_factory=ImageFeatureSummary)


@dataclass(slots=True)
class _Pairs:
    """Confirmed pairs as a graph, and the distances behind each edge."""

    edges: dict[int, dict[int, float]] = field(default_factory=dict)
    evidence: dict[tuple[int, int], tuple[int, int, int, float]] = field(default_factory=dict)
    candidates: int = 0

    def add(self, a: int, b: int, hashes: tuple[int, int, int], colour: float) -> None:
        distance = sum(hashes) / 3
        self.edges.setdefault(a, {})[b] = distance
        self.edges.setdefault(b, {})[a] = distance
        self.evidence[(min(a, b), max(a, b))] = (*hashes, colour)


class SimilarImageMatcher:
    """Groups near-duplicate pictures among the present images of enabled roots."""

    name = "similar_image"
    version = 1

    def __init__(
        self,
        db: Database,
        *,
        threshold: int | str = PRESETS["normal"],
        include_exact: bool = False,
        workers: int = 0,
        reader_for: ReaderLookup = default_reader_for,
    ) -> None:
        self._db = db
        self.thresholds = Thresholds.of(threshold)
        self._include_exact = include_exact
        self._workers = workers
        self._reader_for = reader_for

    def run(self, job: JobContext) -> SimilarResult:
        """Compute lacking features, compare, and replace the stored similar groups.

        A cancelled run leaves the previous groups as they were and keeps the features.
        """
        summary = ensure_image_features(
            self._db, job, reader_for=self._reader_for, workers=self._workers
        )
        features = load_image_features(self._db, job)
        pairs = self._confirmed_pairs(features, job)
        with job.stage(STAGE_GROUPS) as stage:
            groups = self._groups(features, pairs, job)
            stage.advance(len(groups))
            job.raise_if_cancelled()
            run = MatchesRepo(self._db).replace_run(
                MatchKind.SIMILAR_IMAGE,
                _checked(groups, job),
                matcher=self.name,
                matcher_version=self.version,
                params={
                    "threshold": self.thresholds.bits,
                    "include_exact": self._include_exact,
                },
            )
        result = SimilarResult(
            run=run,
            groups=len(groups),
            reclaimable_bytes=sum(group.reclaimable_bytes for group in groups),
            images=len(features),
            low_detail=int(features.low_detail.sum()),
            candidates=pairs.candidates,
            confirmed=len(pairs.evidence),
            features=summary,
        )
        log.info(
            "similar images: %d groups from %d confirmed of %d candidate pairs among %d"
            " pictures (%d low detail, left out); threshold %d",
            result.groups,
            result.confirmed,
            result.candidates,
            result.images,
            result.low_detail,
            self.thresholds.bits,
        )
        return result

    # --- pairs ---

    def _confirmed_pairs(self, features: ImageFeatures, job: JobContext) -> _Pairs:
        usable = np.flatnonzero(~features.low_detail)
        index = HashIndex(usable.astype(np.int64), features.phash[usable])
        pairs = _Pairs()
        limits = self.thresholds
        content = self._contents(features)
        with job.stage(STAGE_COMPARE, len(usable)) as stage:
            for first, second, _ in index.pair_chunks(limits.candidate_bits):
                job.raise_if_cancelled()
                a, b = first.astype(np.intp), second.astype(np.intp)
                pairs.candidates += len(a)
                distances = features.hash_distances(a, b)
                votes = (distances <= limits.bits).sum(axis=0) >= 2
                votes &= content[a] != content[b]
                chosen = np.flatnonzero(votes)
                colours = features.colour_distances(a[chosen], b[chosen])
                for row, colour in zip(chosen.tolist(), colours.tolist(), strict=True):
                    if colour <= limits.colour:
                        hashes = tuple(int(d) for d in distances[:, row])
                        found = (hashes[0], hashes[1], hashes[2])
                        pairs.add(int(a[row]), int(b[row]), found, colour)
            stage.advance(len(usable))
        return pairs

    def _contents(self, features: ImageFeatures) -> NDArray[np.int64]:
        """A number for each row, equal only for pictures known to be identical files.

        Such pairs are exact duplicates and no business of this matcher. They are left out
        before they are looked at: two thousand copies of one file are two million pairs.
        """
        numbers = -1 - np.arange(len(features), dtype=np.int64)
        if self._include_exact:
            return numbers
        full = FeaturesRepo(self._db).iter_values(FEATURE_FULL, FULL_VERSION, [MediaType.IMAGE])
        known: dict[bytes, int] = {}
        ids, contents = [], []
        for file_id, value in full:
            ids.append(file_id)
            contents.append(known.setdefault(value, len(known)))
        hashed = np.array(ids, dtype=np.int64)
        rows = np.searchsorted(features.ids, hashed)
        here = np.flatnonzero(rows < len(features))
        here = here[features.ids[rows[here]] == hashed[here]]
        numbers[rows[here]] = np.array(contents, dtype=np.int64)[here]
        return numbers

    # --- groups ---

    def _groups(self, features: ImageFeatures, pairs: _Pairs, job: JobContext) -> list[MatchGroup]:
        limits = self.thresholds

        def compatible(a: int, b: int) -> bool:
            rows = np.array([a]), np.array([b])
            return int((features.hash_distances(*rows) <= limits.member_bits).sum()) >= 2

        stars = [s for s in star_groups(pairs.edges, compatible, job.cancel) if s.members]
        job.raise_if_cancelled()
        ids = (int(features.ids[row]) for star in stars for row in (star.centre, *_rows(star)))
        sizes = {
            file_id: record.signature.size
            for file_id, record in FilesRepo(self._db).get_many(ids).items()
        }
        return [_match_group(star, features, pairs, sizes) for star in stars]


def _rows(star: Star) -> Iterator[int]:
    return (row for row, _ in star.members)


def _match_group(
    star: Star, features: ImageFeatures, pairs: _Pairs, sizes: Mapping[int, int]
) -> MatchGroup:
    """The stored group: the centre first, then members with their distance to it.

    Which file is kept is not known here, so ``reclaimable_bytes`` assumes the largest stays.
    """
    centre = int(features.ids[star.centre])
    members = [
        MatchMember(
            centre,
            0.0,
            {"centre": True, "trimmed": bool(features.trimmed[star.centre])},
        )
    ]
    for row, distance in star.members:
        dhash, phash, whash, colour = pairs.evidence[(min(row, star.centre), max(row, star.centre))]
        evidence = {
            "dhash": dhash,
            "phash": phash,
            "whash": whash,
            "colour": round(colour, 3),
            "trimmed": bool(features.trimmed[row]),
        }
        members.append(MatchMember(int(features.ids[row]), round(distance, 3), evidence))
    worst = max(distance for _, distance in star.members)
    member_sizes = [sizes.get(member.file_id, 0) for member in members]
    return MatchGroup(
        kind=MatchKind.SIMILAR_IMAGE,
        members=tuple(members),
        confidence=round(max(0.0, 1.0 - worst / CONFIDENCE_BITS), 3),
        reclaimable_bytes=sum(member_sizes) - max(member_sizes),
    )


def _checked(groups: Iterable[MatchGroup], job: JobContext) -> Iterator[MatchGroup]:
    """The groups, stopping the store (and keeping the previous run) on cancel."""
    for group in groups:
        job.raise_if_cancelled()
        yield group
    job.raise_if_cancelled()
