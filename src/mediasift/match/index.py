"""Find 64-bit hashes within a Hamming radius of each other, exactly, without comparing all pairs.

Multi-index hashing: every hash is cut into four bands of 16 bits. Two hashes within ``r``
bits of each other differ in the four bands by at most ``r`` bits in total, so in some band
they differ by at most ``r // 4`` bits (pigeonhole). For each band the index keeps the band
values sorted; a lookup tries every value within ``r // 4`` bits of the query's band (1, 17,
137 or 697 values for 0 to 3 bits) in a table of where each value starts, and every hash found
that way is checked on all 64 bits. Nothing within the radius is missed and nothing beyond it
is returned. The last band is looked up one bit tighter where the others leave it no more
(:func:`_band_bits`).

It was chosen over a BK-tree because it is a handful of vectorised NumPy calls per band and
its cost does not depend on how the hashes are spread over the space.

A pair is reported once: by the first band in which its two hashes are close enough. So no
set of candidates is ever deduplicated, and work is cut into batches of bounded size, which
keeps memory flat however many hashes share a band value.

With 100,000 hashes nearly all of the time goes into checking candidates, some thousand for
each hash. So every band keeps the hashes in its own order: the candidates of a probe are then
read one after the other and not from places all over the memory, and everything else is done
for the few that are left.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from itertools import combinations

import numpy as np
from numpy.typing import NDArray

BANDS = 4
BAND_BITS = 16
_BAND_MASK = np.uint64((1 << BAND_BITS) - 1)
_SHIFTS = tuple(np.uint64(BAND_BITS * (BANDS - 1 - band)) for band in range(BANDS))

MAX_BAND_RADIUS = 4
"""Beyond this many bits per band (a radius of 20 or more) probing costs more than scanning,
and the index compares every pair instead, in blocks."""

BATCH = 1 << 18
"""Candidates looked at together: some MB of working arrays, about what a processor caches."""
TOGETHER = 1 << 16
"""Band values looked up together, for the same reason."""
PROBES = 1 << 20
"""Band values looked up for one batch of pairs."""

Ids = NDArray[np.int64]
Hashes = NDArray[np.uint64]
Distances = NDArray[np.uint8]
Positions = NDArray[np.intp]
Pairs = tuple[Ids, Ids, Distances]


@cache
def band_masks(bits: int) -> Hashes:
    """Every 16-bit value with at most ``bits`` bits set, fewest bits first; none for -1."""
    masks = [
        sum(1 << bit for bit in chosen)
        for count in range(bits + 1)
        for chosen in combinations(range(BAND_BITS), count)
    ]
    array = np.array(masks, dtype=np.uint64)
    array.setflags(write=False)
    return array


def band_of(hashes: Hashes, band: int) -> Hashes:
    """Band ``band`` (0 is the highest 16 bits) of every hash."""
    return (hashes >> _SHIFTS[band]) & _BAND_MASK


@dataclass(frozen=True, slots=True)
class _Band:
    """One band, sorted. The hashes whose band is ``v`` are ``order[starts[v]:ends[v]]``: a table
    for all 65536 values turns every probe into two lookups instead of a binary search.
    ``hashes`` are the hashes in this order."""

    starts: Positions
    ends: Positions
    order: Positions
    hashes: Hashes


class HashIndex:
    """Exact radius search over 64-bit hashes; see the module docstring.

    ``ids`` name the hashes in results and must be unique. Equal hashes are fine.
    """

    def __init__(self, ids: Ids, hashes: Hashes) -> None:
        self.ids = np.ascontiguousarray(ids, dtype=np.int64)
        self.hashes = np.ascontiguousarray(hashes, dtype=np.uint64)
        if self.ids.shape != self.hashes.shape or self.ids.ndim != 1:
            raise ValueError("ids and hashes must be one-dimensional and of the same length")
        if len(np.unique(self.ids)) != len(self.ids):
            raise ValueError("ids must be unique")
        self._bands = []
        for band in range(BANDS):
            values = band_of(self.hashes, band)
            order = np.argsort(values, kind="stable")
            every = np.arange((1 << BAND_BITS) + 1, dtype=np.uint64)
            starts = np.searchsorted(values[order], every, side="left").astype(np.intp)
            self._bands.append(_Band(starts[:-1], starts[1:], order, self.hashes[order]))

    def __len__(self) -> int:
        return len(self.ids)

    def query(self, value: int | np.uint64, radius: int) -> tuple[Ids, Distances]:
        """Ids of the hashes within ``radius`` bits of ``value``, and their distances, by id."""
        _, ids, distances = self.query_many(np.array([value], dtype=np.uint64), radius)
        return ids, distances

    def query_many(self, values: Hashes, radius: int) -> tuple[Positions, Ids, Distances]:
        """:meth:`query` for every one of ``values``, in one go: the number of the value, the id
        and the distance of each hash found, by value and then by id."""
        _check_radius(radius)
        if radius // BANDS > MAX_BAND_RADIUS:
            every = np.arange(len(self), dtype=np.intp)
            found = [
                self._near(np.full(len(self), owner, dtype=np.intp), every, value, radius)
                for owner, value in enumerate(values)
            ]
        else:
            found = list(self._probe(values, radius))
        if not found:
            empty = np.zeros(0, dtype=np.intp)
            return empty, self.ids[empty], np.zeros(0, dtype=np.uint8)
        owners, positions, distances = (
            np.concatenate(columns) for columns in zip(*found, strict=True)
        )
        ids = self.ids[positions]
        order = np.lexsort((ids, owners))
        return owners[order], ids[order], distances[order]

    def pairs(self, radius: int) -> Iterator[tuple[int, int, int]]:
        """Every pair of hashes within ``radius`` bits: (smaller id, larger id, distance)."""
        for first, second, distances in self.pair_chunks(radius):
            yield from zip(first.tolist(), second.tolist(), distances.tolist(), strict=True)

    def pair_chunks(self, radius: int) -> Iterator[Pairs]:
        """The pairs of :meth:`pairs` as arrays, in batches of bounded size, in no order.

        Each hash is looked up in turn, many at once; a pair is kept by the lookup of the
        hash that comes first in the index, so it is found once.
        """
        _check_radius(radius)
        if radius // BANDS > MAX_BAND_RADIUS:
            yield from self._scan_pairs(radius)
            return
        step = max(1, PROBES // (len(band_masks(radius // BANDS)) * BANDS))
        starts = [table.starts.copy() for table in self._bands]
        for start in range(0, len(self), step):
            rows = np.arange(start, min(start + step, len(self)), dtype=np.intp)
            queries = self.hashes[rows]
            for owners, positions, distances in self._probe(queries, radius, starts):
                later = positions > rows[owners]
                yield self._as_pairs(rows[owners[later]], positions[later], distances[later])
            # Equal band values lie in order of their place in the index, so the rows that were
            # looked up now come first among theirs: nobody has to look at them again.
            for band, first in enumerate(starts):
                first += np.bincount(band_of(queries, band).astype(np.intp), minlength=len(first))

    # --- internals ---

    def _probe(
        self, queries: Hashes, radius: int, starts: list[Positions] | None = None
    ) -> Iterator[tuple[Positions, Positions, Distances]]:
        """(query number, index position, distance) of the hashes within ``radius`` of each query.

        A hash is reported once per query, by the first band in which it is close enough.
        ``starts``: for each band, where to begin among the hashes of each band value.
        """
        for band in range(BANDS):
            masks = band_masks(_band_bits(radius, band))
            some = max(1, TOGETHER // max(1, len(masks)))
            for start in range(0, len(queries), some):
                block = queries[start : start + some]
                low = self._bands[band].starts if starts is None else starts[band]
                for owners, positions, distances in self._probe_band(block, radius, band, low):
                    yield owners + start, positions, distances

    def _probe_band(
        self, queries: Hashes, radius: int, band: int, starts: Positions
    ) -> Iterator[tuple[Positions, Positions, Distances]]:
        """What :meth:`_probe` finds by one band."""
        table, masks = self._bands[band], band_masks(_band_bits(radius, band)).astype(np.intp)
        probes = (band_of(queries, band).astype(np.intp)[:, None] ^ masks[None, :]).reshape(-1)
        low = starts.take(probes)
        counts = table.ends.take(probes) - low
        hit = np.flatnonzero(counts)
        low, counts, probe_owner = low[hit], counts[hit], hit // max(1, len(masks))
        for part in _batches(counts):
            ends = np.cumsum(counts[part])
            places = _expand(low[part], counts[part], ends)
            xor = np.repeat(queries[probe_owner[part]], counts[part])
            xor ^= table.hashes[places]
            distances = np.bitwise_count(xor)
            near = np.flatnonzero(distances <= radius)
            fresh = np.ones(len(near), dtype=np.bool_)
            for earlier in range(band):
                # Leave out what an earlier band has already reported.
                fresh &= np.bitwise_count(band_of(xor[near], earlier)) > radius // BANDS
            near = near[fresh]
            owners = probe_owner[part][np.searchsorted(ends, near, side="right")]
            yield owners, table.order[places[near]], distances[near]

    def _scan_pairs(self, radius: int) -> Iterator[Pairs]:
        """All pairs by comparing every hash with every later one, a block at a time."""
        count = len(self)
        for row in range(count - 1):
            later = np.arange(row + 1, count, dtype=np.intp)
            rows = np.full(len(later), row, dtype=np.intp)
            yield self._as_pairs(*self._near(rows, later, self.hashes[row], radius))

    def _near(
        self, owners: Positions, positions: Positions, value: np.uint64, radius: int
    ) -> tuple[Positions, Positions, Distances]:
        distances = np.bitwise_count(self.hashes[positions] ^ value)
        keep = distances <= radius
        return owners[keep], positions[keep], distances[keep]

    def _as_pairs(self, a: Positions, b: Positions, distances: Distances) -> Pairs:
        first, second = self.ids[a], self.ids[b]
        return np.minimum(first, second), np.maximum(first, second), distances


def _band_bits(radius: int, band: int) -> int:
    """How many bits a hash may differ by in this band to be looked up by it.

    ``radius // BANDS`` in every band is enough. In the last band one less will do, unless the
    radius is one short of a multiple of ``BANDS``: a hash that no earlier band finds differs in
    each of them by more than that already, which leaves the last band less.
    """
    bits = radius // BANDS
    return bits - 1 if band == BANDS - 1 and radius % BANDS < BANDS - 1 else bits


def _batches(counts: NDArray[np.intp]) -> Iterator[slice]:
    """Consecutive ranges of probes whose matches add up to about ``BATCH`` at most.

    A probe that matches more than that on its own is a range by itself.
    """
    ends = np.cumsum(counts)
    start = 0
    while start < len(counts):
        base = int(ends[start - 1]) if start else 0
        stop = int(np.searchsorted(ends, base + BATCH, side="right"))
        stop = max(stop, start + 1)
        yield slice(start, stop)
        start = stop


def _expand(starts: Positions, counts: Positions, ends: Positions) -> Positions:
    """``concatenate([arange(s, s + c) for s, c in zip(starts, counts)])``, vectorised.
    ``ends`` are the running sums of ``counts``."""
    expanded: Positions = np.repeat(starts - (ends - counts), counts)
    expanded += np.arange(len(expanded), dtype=np.intp)
    return expanded


def _check_radius(radius: int) -> None:
    if not 0 <= radius <= 64:
        raise ValueError(f"a radius is between 0 and 64 bits, not {radius}")
