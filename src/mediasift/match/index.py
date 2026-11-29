"""Find 64-bit hashes within a Hamming radius of each other, exactly, without comparing all pairs.

Multi-index hashing: every hash is cut into four bands of 16 bits. Two hashes within ``r``
bits of each other differ in the four bands by at most ``r`` bits in total, so in some band
they differ by at most ``r // 4`` bits (pigeonhole). For each band the index keeps the band
values sorted; a lookup tries every value within ``r // 4`` bits of the query's band (1, 17,
137 or 697 values for 0 to 3 bits) in a table of where each value starts, and every hash found
that way is checked on all 64 bits. Nothing within the radius is missed and nothing beyond it
is returned.

It was chosen over a BK-tree because it is a handful of vectorised NumPy calls per band and
its cost does not depend on how the hashes are spread over the space.

A pair is reported once: by the first band in which its two hashes are close enough. So no
set of candidates is ever deduplicated, and work is cut into batches of bounded size, which
keeps memory flat however many hashes share a band value.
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

BATCH = 1 << 20
"""Candidates looked at together: some tens of MB of working arrays."""

Ids = NDArray[np.int64]
Hashes = NDArray[np.uint64]
Distances = NDArray[np.uint8]
Positions = NDArray[np.intp]


@cache
def band_masks(bits: int) -> Hashes:
    """Every 16-bit value with at most ``bits`` bits set, fewest bits first."""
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
    """One band, sorted. The hashes whose band is ``v`` are ``order[starts[v]:starts[v + 1]]``:
    a table of 65537 starts turns every probe into two lookups instead of a binary search."""

    starts: Positions
    order: Positions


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
            self._bands.append(_Band(starts, order))

    def __len__(self) -> int:
        return len(self.ids)

    def query(self, value: int | np.uint64, radius: int) -> tuple[Ids, Distances]:
        """Ids of the hashes within ``radius`` bits of ``value``, and their distances, by id."""
        _check_radius(radius)
        query = np.array([value], dtype=np.uint64)
        if radius // BANDS > MAX_BAND_RADIUS:
            found = [np.arange(len(self), dtype=np.intp)]
        else:
            found = [positions for _, positions in self._probe(query, radius // BANDS)]
        positions = np.concatenate([np.zeros(0, dtype=np.intp), *found])
        distances = np.bitwise_count(self.hashes[positions] ^ query[0])
        keep = distances <= radius
        ids, distances = self.ids[positions[keep]], distances[keep]
        order = np.argsort(ids, kind="stable")
        return ids[order], distances[order]

    def pairs(self, radius: int) -> Iterator[tuple[int, int, int]]:
        """Every pair of hashes within ``radius`` bits: (smaller id, larger id, distance)."""
        for first, second, distances in self.pair_chunks(radius):
            yield from zip(first.tolist(), second.tolist(), distances.tolist(), strict=True)

    def pair_chunks(self, radius: int) -> Iterator[tuple[Ids, Ids, Distances]]:
        """The pairs of :meth:`pairs` as arrays, in batches of bounded size, in no order.

        Each hash is looked up in turn, many at once; a pair is kept by the lookup of the
        hash that comes first in the index, so it is found once.
        """
        _check_radius(radius)
        if radius // BANDS > MAX_BAND_RADIUS:
            yield from self._scan_pairs(radius)
            return
        bits = radius // BANDS
        step = max(1, BATCH // (len(band_masks(bits)) * BANDS))
        for start in range(0, len(self), step):
            rows = np.arange(start, min(start + step, len(self)), dtype=np.intp)
            for owners, positions in self._probe(self.hashes[rows], bits, after=rows):
                yield self._verified(rows[owners], positions, radius)

    # --- internals ---

    def _probe(
        self, queries: Hashes, bits: int, after: Positions | None = None
    ) -> Iterator[tuple[Positions, Positions]]:
        """(query number, index position) of the hashes some band puts near each query.

        A hash is reported once per query, by the first band in which it is close enough;
        with ``after``, only hashes placed after the query's own position are reported.
        """
        masks = band_masks(bits)
        probe_owner = np.repeat(np.arange(len(queries), dtype=np.intp), len(masks))
        for band, table in enumerate(self._bands):
            probes = (band_of(queries, band)[:, None] ^ masks[None, :]).reshape(-1)
            probes = probes.astype(np.intp)
            low = table.starts[probes]
            counts = table.starts[probes + 1] - low
            for part in _batches(counts):
                owners = np.repeat(probe_owner[part], counts[part])
                positions = table.order[_expand(low[part], counts[part])]
                if after is not None:
                    later = positions > after[owners]
                    owners, positions = owners[later], positions[later]
                if band:
                    # Leave out what an earlier band has already reported.
                    xor = self.hashes[positions] ^ queries[owners]
                    earlier = np.stack([np.bitwise_count(band_of(xor, b)) for b in range(band)])
                    fresh = ~(earlier <= bits).any(axis=0)
                    owners, positions = owners[fresh], positions[fresh]
                yield owners, positions

    def _scan_pairs(self, radius: int) -> Iterator[tuple[Ids, Ids, Distances]]:
        """All pairs by comparing every hash with every later one, a block at a time."""
        count = len(self)
        for row in range(count - 1):
            later = np.arange(row + 1, count, dtype=np.intp)
            yield self._verified(np.full(len(later), row, dtype=np.intp), later, radius)

    def _verified(self, a: Positions, b: Positions, radius: int) -> tuple[Ids, Ids, Distances]:
        distances = np.bitwise_count(self.hashes[a] ^ self.hashes[b])
        keep = distances <= radius
        first, second = self.ids[a[keep]], self.ids[b[keep]]
        return np.minimum(first, second), np.maximum(first, second), distances[keep]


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


def _expand(starts: Positions, counts: Positions) -> Positions:
    """``concatenate([arange(s, s + c) for s, c in zip(starts, counts)])``, vectorised."""
    total = int(counts.sum())
    if not total:
        return np.zeros(0, dtype=np.intp)
    offsets = np.arange(total, dtype=np.intp) - np.repeat(np.cumsum(counts) - counts, counts)
    expanded: Positions = np.repeat(starts, counts) + offsets
    return expanded


def _check_radius(radius: int) -> None:
    if not 0 <= radius <= 64:
        raise ValueError(f"a radius is between 0 and 64 bits, not {radius}")
