"""HashIndex: radius search and all pairs, compared with brute force."""

from __future__ import annotations

import time

import numpy as np
import pytest
from numpy.typing import NDArray

from mediasift.match import index as index_module
from mediasift.match.index import HashIndex, band_masks

Pair = tuple[int, int, int]


def random_hashes(rng: np.random.Generator, count: int) -> NDArray[np.uint64]:
    return rng.integers(0, 2**64, size=count, dtype=np.uint64)


def flip(rng: np.random.Generator, value: np.uint64, bits: int) -> np.uint64:
    chosen = rng.choice(64, size=bits, replace=False)
    mask = sum(1 << int(bit) for bit in chosen)
    return np.uint64(int(value) ^ mask)


def clustered_hashes(rng: np.random.Generator, centres: int, per: int) -> NDArray[np.uint64]:
    """Hashes around a few centres, 0 to 14 bits away, with exact repeats."""
    values = []
    for centre in random_hashes(rng, centres):
        values.append(centre)
        values.append(centre)  # an equal hash under another id
        values.extend(flip(rng, centre, int(rng.integers(0, 15))) for _ in range(per))
    return np.array(values, dtype=np.uint64)


def shuffled_ids(rng: np.random.Generator, count: int) -> NDArray[np.int64]:
    """Unique ids in no particular order, so that results are not ordered by accident."""
    return rng.permutation(np.arange(10, 10 + 3 * count, 3, dtype=np.int64))


def brute_pairs(ids: NDArray[np.int64], hashes: NDArray[np.uint64], radius: int) -> set[Pair]:
    found = set()
    for i in range(len(ids)):
        distances = np.bitwise_count(hashes[i + 1 :] ^ hashes[i])
        for offset in np.nonzero(distances <= radius)[0]:
            j = i + 1 + int(offset)
            a, b = sorted((int(ids[i]), int(ids[j])))
            found.add((a, b, int(distances[offset])))
    return found


def brute_query(
    ids: NDArray[np.int64], hashes: NDArray[np.uint64], value: np.uint64, radius: int
) -> list[tuple[int, int]]:
    distances = np.bitwise_count(hashes ^ value)
    return sorted((int(i), int(d)) for i, d in zip(ids, distances, strict=True) if d <= radius)


def as_list(result: tuple[NDArray[np.int64], NDArray[np.uint8]]) -> list[tuple[int, int]]:
    return list(zip(result[0].tolist(), result[1].tolist(), strict=True))


@pytest.mark.parametrize("radius", range(20))
def test_pairs_and_queries_equal_brute_force(radius: int) -> None:
    rng = np.random.default_rng(radius)
    hashes = np.concatenate([clustered_hashes(rng, 12, 15), random_hashes(rng, 150)])
    ids = shuffled_ids(rng, len(hashes))
    index = HashIndex(ids, hashes)

    pairs = list(index.pairs(radius))
    assert len(pairs) == len(set(pairs)), "a pair was reported twice"
    assert set(pairs) == brute_pairs(ids, hashes, radius)
    assert all(a < b for a, b, _ in pairs)

    for value in [*hashes[::17], *random_hashes(rng, 5)]:
        assert as_list(index.query(value, radius)) == brute_query(ids, hashes, value, radius)


@pytest.mark.parametrize("radius", [0, 3, 4, 7, 9, 12, 16, 19, 20, 24])
def test_exact_radius_edges(radius: int) -> None:
    """Hashes exactly at the radius are found, one bit further are not, however bits fall."""
    rng = np.random.default_rng(100 + radius)
    centre = random_hashes(rng, 1)[0]
    near = [flip(rng, centre, radius) for _ in range(30)]
    far = [flip(rng, centre, radius + 1) for _ in range(30)]
    # Concentrated in one band, and spread evenly over all four.
    in_one_band = np.uint64(int(centre) ^ ((1 << min(radius, 16)) - 1))
    hashes = np.array([centre, *near, *far, in_one_band], dtype=np.uint64)
    ids = np.arange(len(hashes), dtype=np.int64)
    index = HashIndex(ids, hashes)

    found = dict(as_list(index.query(centre, radius)))
    assert set(range(1, 31)) <= set(found)
    assert not set(range(31, 61)) & set(found)
    assert 61 in found
    assert {(a, b) for a, b, _ in index.pairs(radius) if a == 0} == {(0, i) for i in found if i}


def test_duplicates_only() -> None:
    hashes = np.full(50, 0x0123456789ABCDEF, dtype=np.uint64)
    index = HashIndex(np.arange(50, dtype=np.int64), hashes)
    pairs = list(index.pairs(0))
    assert len(pairs) == 50 * 49 // 2
    assert {d for _, _, d in pairs} == {0}


def test_batches_stay_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    """With tiny batches, many equal band values are cut up and still found once each."""
    monkeypatch.setattr(index_module, "BATCH", 7)
    rng = np.random.default_rng(5)
    hashes = clustered_hashes(rng, 6, 20)
    ids = shuffled_ids(rng, len(hashes))
    pairs = list(HashIndex(ids, hashes).pairs(10))
    assert len(pairs) == len(set(pairs))
    assert set(pairs) == brute_pairs(ids, hashes, 10)


@pytest.mark.parametrize("radius", [0, 2, 10, 14, 21])
def test_many_queries_at_once(radius: int) -> None:
    rng = np.random.default_rng(radius)
    hashes = np.concatenate([clustered_hashes(rng, 8, 15), random_hashes(rng, 100)])
    ids = shuffled_ids(rng, len(hashes))
    index = HashIndex(ids, hashes)
    values = np.concatenate([hashes[::9], random_hashes(rng, 5), hashes[:1]])
    owners, found, distances = index.query_many(values, radius)
    assert list(owners) == sorted(owners)
    for number, value in enumerate(values):
        mine = owners == number
        assert as_list((found[mine], distances[mine])) == brute_query(ids, hashes, value, radius)
    nothing = index.query_many(np.zeros(0, dtype=np.uint64), radius)
    assert [len(part) for part in nothing] == [0, 0, 0]


def test_empty_and_single() -> None:
    empty = HashIndex(np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.uint64))
    assert list(empty.pairs(10)) == []
    assert as_list(empty.query(5, 10)) == []
    one = HashIndex(np.array([7], dtype=np.int64), np.array([5], dtype=np.uint64))
    assert list(one.pairs(64)) == []
    assert as_list(one.query(4, 1)) == [(7, 1)]


def test_bad_input() -> None:
    with pytest.raises(ValueError, match="unique"):
        HashIndex(np.array([1, 1], dtype=np.int64), np.array([1, 2], dtype=np.uint64))
    with pytest.raises(ValueError, match="same length"):
        HashIndex(np.array([1], dtype=np.int64), np.array([1, 2], dtype=np.uint64))
    with pytest.raises(ValueError, match="radius"):
        HashIndex(np.array([1], dtype=np.int64), np.array([1], dtype=np.uint64)).query(1, 65)


def test_band_masks() -> None:
    assert [len(band_masks(bits)) for bits in range(4)] == [1, 17, 137, 697]
    assert all(int(m).bit_count() <= 3 for m in band_masks(3))


def _timed_pairs(count: int, radius: int) -> tuple[float, int]:
    rng = np.random.default_rng(count)
    hashes = random_hashes(rng, count)
    # Plant a few near pairs, so the run has something to find.
    hashes[1::1000] = [flip(rng, h, 6) for h in hashes[0::1000][: len(hashes[1::1000])]]
    index = HashIndex(np.arange(count, dtype=np.int64), hashes)
    started = time.perf_counter()
    found = sum(len(first) for first, _, _ in index.pair_chunks(radius))
    return time.perf_counter() - started, found


def test_pairs_of_20k_hashes_are_quick() -> None:
    elapsed, found = _timed_pairs(20_000, 10)
    assert found >= 20
    assert elapsed < 10


@pytest.mark.bench
def test_pairs_of_100k_hashes() -> None:
    elapsed, found = _timed_pairs(100_000, 10)
    print(f"100k hashes, radius 10: {found} pairs in {elapsed:.2f} s")
    assert found >= 100
    assert elapsed < 30
