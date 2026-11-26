"""Perceptual features of a picture, for finding near duplicates (pure NumPy, no I/O).

Every feature comes from one upright RGB picture as a reader returns it, already reduced to
a few hundred pixels a side. What is computed, in order:

1. **Border trimming.** Screenshots of photos and letterboxed copies carry near-uniform bars.
   Each side's bar is measured on its own (the top and bottom bars of a phone screenshot need
   not have the same colour) and cut off when what is left is at least a quarter of the
   picture. The hashes describe what is left; ``pmeta`` keeps the box and the pHash of the
   whole picture, so a matcher can still compare two copies that were trimmed differently.
2. **One working grid.** The luminance (Rec. 601 luma, what grayscale conversions produce) of
   the trimmed picture is area-averaged to 64x64 with exact fractional pixel weights, in
   NumPy. Pillow's resampling filters are not used: their output may change between Pillow
   versions, and a hash that moves with a library upgrade would silently invalidate every
   stored value. Area averaging also removes sensor and JPEG noise, which is why it is
   preferred to a sharper filter here.
3. **Four 64-bit hashes** of that grid, 8 bytes each, first bit in the high bit of the first
   byte (big-endian), so ``int.from_bytes(value, "big")`` is the hash as a number:

   - ``ahash``: 8x8 block means above their mean.
   - ``dhash``: 9x8 grid (9 columns), each cell darker than its right neighbour.
   - ``phash``: 32x32 grid, 2D DCT-II through a precomputed orthonormal matrix, the 64
     lowest AC frequencies in zigzag order above their median. The DC term is left out: it
     only says how bright the picture is, and as a bit it would be 1 almost always.
   - ``whash``: own Haar transform down to 4x4; the approximation band and the three detail
     bands of that level, 16 bits each, every band above its own median. It looks at edges
     of a different scale and direction than the others, so it disagrees with them about
     unrelated pictures more often than another block-mean hash would.

4. **Low detail.** A picture with almost no structure (one colour, a faint gradient, a dark
   frame) gives hashes made of noise, and those would match each other. ``pmeta`` flags it
   and a matcher must not use its hashes for near matching.
5. **Colour signature** (``colour``, 48 bytes): a 4x4 grid of mean Y, Cb and Cr of the
   trimmed picture, for confirming candidates. See :func:`colour_distance`.

The arithmetic is float64 NumPy, so equal pixels give equal features on a machine; across
machines a value exactly at a threshold may in theory round the other way, which costs a
perceptual hash one bit at most.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import NDArray

from mediasift.core.types import MediaType

if TYPE_CHECKING:
    from PIL.Image import Image

FEATURE_AHASH = "ahash"
FEATURE_DHASH = "dhash"
FEATURE_PHASH = "phash"
FEATURE_WHASH = "whash"
FEATURE_COLOUR = "colour"
FEATURE_PMETA = "pmeta"
PERCEPTUAL_VERSION = 1
"""Version of every perceptual feature: they are always computed and stored together."""

HASH_FEATURES = (FEATURE_AHASH, FEATURE_DHASH, FEATURE_PHASH, FEATURE_WHASH)
ALL_FEATURES = (*HASH_FEATURES, FEATURE_COLOUR, FEATURE_PMETA)
VERSIONS: Mapping[str, int] = dict.fromkeys(ALL_FEATURES, PERCEPTUAL_VERSION)

HASH_BITS = 64
HASH_BYTES = 8
COLOUR_GRID = 4
COLOUR_BYTES = 3 * COLOUR_GRID * COLOUR_GRID

WORK = 64
"""Side of the luminance grid every hash is derived from."""

LOW_DETAIL_STD = 3.0
"""Below this standard deviation of the 64x64 luma grid (0-255) a picture is low detail.

Area averaging has removed pixel noise by then, so what is left is structure. Generated
scenes stay far above it (see the tests' table), a flat frame with noise far below.
"""

BORDER_TOLERANCE = 12
"""Largest difference (0-255, any channel) from the bar's colour that still counts as bar."""
BORDER_OUTLIERS = 0.02
"""Share of a line's pixels that may differ more, for specks and compression ringing."""
BORDER_MIN_KEPT = 0.25
"""Trim only when at least this share of the area is left."""
BORDER_MIN_SIDE = 0.01
"""Thinner bars (share of the side, and at least two pixels) are left alone: a single dark
edge line is common in scans and would make two copies trim differently for nothing."""

GRAY_CHROMA = 3.0
"""Largest Cb or Cr offset from neutral (0-255 scale) of a cell in a grayscale signature."""
LUMA_FLOOR = 4.0
"""Smallest spread of a signature's luma grid used for normalising: keeps flat grids sane."""
CHROMA_SCALE = 64.0
"""Mean chroma difference (0-255 scale) that adds 1.0 to a colour distance."""

_FLAG_TRIMMED = 1
_FLAG_LOW_DETAIL = 2
_META = struct.Struct(">B4Hff8s")
_BOX_SCALE = 65535

_F64 = NDArray[np.float64]
_U8 = NDArray[np.uint8]
_Box = tuple[int, int, int, int]

# Rec. 601 luma and full-range YCbCr, as JPEG and Pillow's grayscale conversion use them.
_YCC = np.array(
    [
        [0.299, 0.587, 0.114],
        [-0.168736, -0.331264, 0.5],
        [0.5, -0.418688, -0.081312],
    ]
)
_YCC_OFFSET = np.array([0.0, 128.0, 128.0])


# --------------------------------------------------------------------------- results


@dataclass(frozen=True, slots=True)
class PerceptualMeta:
    """Facts a matcher needs besides the hashes; stored as the ``pmeta`` feature.

    ``box`` is the kept part as fractions of the picture (left, top, right, bottom);
    ``aspect`` is its width over its height; ``detail`` is the luma spread the low-detail
    flag was decided on; ``full_phash`` is the pHash of the whole, untrimmed picture
    (equal to the ``phash`` feature when nothing was trimmed).
    """

    trimmed: bool
    low_detail: bool
    box: tuple[float, float, float, float]
    aspect: float
    detail: float
    full_phash: bytes

    def to_bytes(self) -> bytes:
        flags = (_FLAG_TRIMMED if self.trimmed else 0) | (
            _FLAG_LOW_DETAIL if self.low_detail else 0
        )
        box = (round(min(max(v, 0.0), 1.0) * _BOX_SCALE) for v in self.box)
        return _META.pack(flags, *box, self.aspect, self.detail, self.full_phash)

    @classmethod
    def from_bytes(cls, value: bytes) -> PerceptualMeta:
        """Read a stored value. Raises ValueError when it is not one."""
        if len(value) != _META.size:
            raise ValueError(f"pmeta is {_META.size} bytes, not {len(value)}")
        flags, left, top, right, bottom, aspect, detail, full = _META.unpack(value)
        box = (left / _BOX_SCALE, top / _BOX_SCALE, right / _BOX_SCALE, bottom / _BOX_SCALE)
        return cls(
            trimmed=bool(flags & _FLAG_TRIMMED),
            low_detail=bool(flags & _FLAG_LOW_DETAIL),
            box=box,
            aspect=aspect,
            detail=detail,
            full_phash=full,
        )


class PerceptualHasher:
    """The ``Hasher`` plugin for still pictures: see the module docstring."""

    name = "perceptual"
    version = PERCEPTUAL_VERSION
    media_types = frozenset({MediaType.IMAGE})

    def compute(self, image: Image) -> Mapping[str, bytes]:
        """All perceptual features of an upright picture. Pure: safe in any thread."""
        return compute_features(image)


def compute_features(image: Image) -> dict[str, bytes]:
    """Every feature in ``ALL_FEATURES`` of an upright picture (any mode, converted to RGB)."""
    rgb = np.asarray(image if image.mode == "RGB" else image.convert("RGB"), dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[0] == 0 or rgb.shape[1] == 0:
        raise ValueError("an empty picture has no perceptual features")
    height, width = rgb.shape[:2]
    left, top, right, bottom = content_box(rgb)
    trimmed = (left, top, right, bottom) != (0, 0, width, height)
    planes = to_ycc(rgb[top:bottom, left:right])
    grids = [area_resize(plane, WORK, WORK) for plane in planes]
    grid = grids[0]
    detail = float(grid.std())
    phash = phash_bits(grid)
    if trimmed:
        luma = rgb.astype(np.float64) @ _YCC[0]
        full_phash = phash_bits(area_resize(luma, WORK, WORK))
    else:
        full_phash = phash
    meta = PerceptualMeta(
        trimmed=trimmed,
        low_detail=detail < LOW_DETAIL_STD,
        box=(left / width, top / height, right / width, bottom / height),
        aspect=(right - left) / (bottom - top),
        detail=detail,
        full_phash=full_phash,
    )
    return {
        FEATURE_AHASH: ahash_bits(grid),
        FEATURE_DHASH: dhash_bits(grid),
        FEATURE_PHASH: phash,
        FEATURE_WHASH: whash_bits(grid),
        FEATURE_COLOUR: colour_signature(grids),
        FEATURE_PMETA: meta.to_bytes(),
    }


# --------------------------------------------------------------------------- borders


def content_box(rgb: _U8) -> _Box:
    """The part of ``rgb`` (height, width, 3) inside near-uniform bars: left, top, right, bottom.

    The whole picture when there are no bars, when it is uniform, or when cutting them would
    leave less than ``BORDER_MIN_KEPT`` of it.
    """
    height, width = rgb.shape[:2]
    whole = (0, 0, width, height)
    top = _bar(rgb, height)
    bottom = _bar(rgb[::-1], height)
    if top + bottom >= height:
        return whole
    columns = rgb[top : height - bottom].transpose(1, 0, 2)
    left = _bar(columns, width)
    right = _bar(columns[::-1], width)
    if left + right >= width:
        return whole
    box = (left, top, width - right, height - bottom)
    kept = (box[2] - box[0]) * (box[3] - box[1])
    return box if kept >= BORDER_MIN_KEPT * width * height else whole


def _bar(lines: _U8, side: int) -> int:
    """How many leading lines of ``lines`` (lines, pixels, 3) share the first line's colour.

    Lines are looked at in growing chunks: most pictures have no bar and stop at the first.
    """
    reference = np.median(lines[0], axis=0).astype(np.int16)
    count, chunk = 0, 8
    while count < len(lines):
        part = lines[count : count + chunk].astype(np.int16)
        deviation = np.abs(part - reference).max(axis=2)
        busy = (deviation > BORDER_TOLERANCE).mean(axis=1) > BORDER_OUTLIERS
        if busy.any():
            count += int(np.argmax(busy))
            break
        count += len(part)
        chunk *= 2
    return count if count >= max(2, math.ceil(BORDER_MIN_SIDE * side)) else 0


# --------------------------------------------------------------------------- grids


def to_ycc(rgb: _U8) -> _F64:
    """Y, Cb and Cr planes of an RGB array, shape (3, height, width)."""
    planes: _F64 = np.tensordot(_YCC, rgb.astype(np.float64), axes=([1], [2]))
    planes += _YCC_OFFSET[:, None, None]
    return planes


def _area_rows(plane: _F64, size: int) -> _F64:
    """Area-average the rows of a 2D array into ``size`` equal spans, exactly.

    Pixels are taken as constant over their extent, so the integral up to any fractional
    position is the running sum plus the covered part of the next pixel; each output is the
    difference of two such integrals over its span. Linear in the pixels, and it enlarges a
    tiny picture as well (repeating pixels) as it reduces a large one.
    """
    count = plane.shape[0]
    running = np.concatenate([np.zeros((1, plane.shape[1])), np.cumsum(plane, axis=0)])
    edges = np.linspace(0.0, count, size + 1)
    whole = np.minimum(edges.astype(np.intp), count - 1)
    integral = running[whole] + (edges - whole)[:, None] * plane[whole]
    spans: _F64 = np.diff(integral, axis=0)
    spans *= size / count
    return spans


def area_resize(plane: _F64, rows: int, columns: int) -> _F64:
    """Area-average a 2D array to ``rows`` x ``columns``."""
    return _area_rows(_area_rows(plane, rows).T, columns).T


def _blocks(grid: _F64, size: int) -> _F64:
    """Means of ``size`` x ``size`` equal blocks of a square grid whose side ``size`` divides."""
    step = grid.shape[0] // size
    means: _F64 = grid.reshape(size, step, size, step).mean(axis=(1, 3))
    return means


def _pack(bits: NDArray[np.bool_]) -> bytes:
    flat = bits.reshape(-1)
    assert flat.size == HASH_BITS
    return np.packbits(flat).tobytes()


# --------------------------------------------------------------------------- hashes


def ahash_bits(grid: _F64) -> bytes:
    """Average hash of the 64x64 working grid."""
    cells = _blocks(grid, 8)
    return _pack(cells > cells.mean())


def dhash_bits(grid: _F64) -> bytes:
    """Horizontal difference hash: 8 rows of 9 cells, each brighter than its right neighbour."""
    cells = area_resize(grid, 8, 9)
    return _pack(cells[:, :-1] > cells[:, 1:])


@cache
def _dct_matrix(size: int) -> _F64:
    """Orthonormal DCT-II matrix: ``D @ x`` transforms the columns of ``x``."""
    k = np.arange(size, dtype=np.float64)[:, None]
    n = np.arange(size, dtype=np.float64)[None, :]
    matrix = np.cos(np.pi * (2 * n + 1) * k / (2 * size)) * math.sqrt(2 / size)
    matrix[0] /= math.sqrt(2)
    matrix.setflags(write=False)
    return matrix


@cache
def _zigzag(count: int) -> tuple[NDArray[np.intp], NDArray[np.intp]]:
    """Row and column of the ``count`` lowest AC frequencies, by ``u + v`` then by row."""
    order = sorted((u + v, u, v) for u in range(16) for v in range(16))[1 : count + 1]
    rows = np.array([u for _, u, _ in order], dtype=np.intp)
    columns = np.array([v for _, _, v in order], dtype=np.intp)
    return rows, columns


def phash_bits(grid: _F64) -> bytes:
    """DCT hash: the 64 lowest AC coefficients of the 32x32 grid above their median."""
    small = _blocks(grid, 32)
    dct = _dct_matrix(32)
    coefficients = (dct @ small @ dct.T)[_zigzag(HASH_BITS)]
    return _pack(coefficients > np.median(coefficients))


def haar_step(plane: _F64) -> tuple[_F64, _F64, _F64, _F64]:
    """One level of the 2D Haar transform: approximation, then left-right, top-bottom and
    diagonal detail, each half the size. Scaled as means, so the approximation is in luma."""
    a, b = plane[0::2, 0::2], plane[0::2, 1::2]
    c, d = plane[1::2, 0::2], plane[1::2, 1::2]
    return (a + b + c + d) / 4, (a - b + c - d) / 4, (a + b - c - d) / 4, (a - b - c + d) / 4


def whash_bits(grid: _F64) -> bytes:
    """Haar wavelet hash: the four 4x4 bands of the fourth level, each above its median."""
    bands: tuple[_F64, ...] = (grid,)
    while bands[0].shape[0] > 4:
        bands = haar_step(bands[0])
    return _pack(np.concatenate([(band > np.median(band)).reshape(-1) for band in bands]))


# --------------------------------------------------------------------------- colour


def colour_signature(grids: Sequence[_F64]) -> bytes:
    """4x4 grid of mean Y, then Cb, then Cr (16 bytes each), from their 64x64 working grids.

    16 divides 64, so these are exact area means of the picture too.
    """
    planes = [_blocks(grid, COLOUR_GRID) for grid in grids]
    values = np.clip(np.rint(np.stack(planes)), 0, 255).astype(np.uint8)
    return values.tobytes()


def _colour_planes(value: bytes) -> tuple[_F64, _F64]:
    if len(value) != COLOUR_BYTES:
        raise ValueError(f"a colour signature is {COLOUR_BYTES} bytes, not {len(value)}")
    cells = COLOUR_GRID * COLOUR_GRID
    data = np.frombuffer(value, dtype=np.uint8).astype(np.float64).reshape(3, cells)
    return data[0], data[1:].T - 128.0


def is_grayscale(colour: bytes) -> bool:
    """True when every cell of a colour signature is neutral grey."""
    _, chroma = _colour_planes(colour)
    return bool(np.abs(chroma).max() <= GRAY_CHROMA)


def colour_distance(a: bytes, b: bytes) -> float:
    """How different two colour signatures look: 0 for the same, 1 or more for unrelated.

    The main term compares the luma grids after each is normalised to mean 0 and spread 1,
    so brightness and contrast changes cost little; it is ``sqrt(2 * (1 - r))`` for the
    correlation ``r`` of the grids, between 0 and 2. The layout matters: the same colours
    rearranged are far apart. When both sides have colour, the mean chroma difference over
    ``CHROMA_SCALE`` is added; a grayscale copy of a colour picture is compared on luma only.
    """
    luma_a, chroma_a = _colour_planes(a)
    luma_b, chroma_b = _colour_planes(b)
    za = (luma_a - luma_a.mean()) / max(float(luma_a.std()), LUMA_FLOOR)
    zb = (luma_b - luma_b.mean()) / max(float(luma_b.std()), LUMA_FLOOR)
    distance = math.sqrt(float(np.mean((za - zb) ** 2)))
    either_gray = min(np.abs(chroma_a).max(), np.abs(chroma_b).max()) <= GRAY_CHROMA
    if not either_gray:
        distance += float(np.linalg.norm(chroma_a - chroma_b, axis=1).mean()) / CHROMA_SCALE
    return distance


# --------------------------------------------------------------------------- distances


def hamming(a: bytes, b: bytes) -> int:
    """Number of differing bits of two hashes of the same length."""
    if len(a) != len(b):
        raise ValueError(f"hashes of {len(a)} and {len(b)} bytes cannot be compared")
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).bit_count()


def to_uint64(value: bytes) -> np.uint64:
    """A stored 64-bit hash as a NumPy number, for :func:`hamming_many`."""
    if len(value) != HASH_BYTES:
        raise ValueError(f"a hash is {HASH_BYTES} bytes, not {len(value)}")
    return np.uint64(int.from_bytes(value, "big"))


def to_uint64_array(values: Iterable[bytes]) -> NDArray[np.uint64]:
    """Stored 64-bit hashes as one NumPy array, in order."""
    data = b"".join(values)
    if len(data) % HASH_BYTES:
        raise ValueError(f"hashes are {HASH_BYTES} bytes each")
    return np.frombuffer(data, dtype=">u8").astype(np.uint64)


def hamming_many(query: np.uint64, array: NDArray[np.uint64]) -> NDArray[np.uint8]:
    """Hamming distance from ``query`` to every hash of ``array``, at once."""
    return np.bitwise_count(np.bitwise_xor(array, np.uint64(query)))
