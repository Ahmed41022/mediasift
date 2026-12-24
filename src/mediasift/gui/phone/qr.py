"""A QR code (ISO/IEC 18004) for a short text: the link the phone's camera reads.

Only what that needs: byte mode, versions 1 to 10, error correction level M (about 15 % of the
symbol may be unreadable). ``encode`` gives a square of booleans, True for a dark module,
without the quiet zone: whoever draws it leaves four light modules around it.

The steps, in the order of the standard:

1. Take the smallest version that holds the text (``_version_for``).
2. Write the bits: the mode (byte), the length, the bytes, a terminator, then fill bytes up to
   what the version holds (``_data_codewords``).
3. Cut them into blocks, give each block its Reed-Solomon codewords and interleave the blocks,
   so that a blot on the symbol costs each block only a little (``_interleaved``).
4. Draw the function patterns (finders, timing, alignment) and keep their places, and those of
   the format and version bits, free of data (``_Grid``).
5. Fill the rest with the codewords, two columns at a time, from the right, up and down in turn.
6. Try all eight masks, each with the format bits that name it, and keep the one with the lowest
   penalty: a mask breaks up large areas and shapes that look like finders.

Where the standard leaves a reading open, the penalty for finder-like shapes counts each
``1011101`` once when four light modules stand before or after it, the quiet zone included.
"""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise

Matrix = tuple[tuple[bool, ...], ...]
"""Rows of modules, top to bottom, each left to right; True is dark."""

# For each version at level M: Reed-Solomon codewords per block, and the data codewords of each
# block (table 9 of the standard).
_BLOCKS: dict[int, tuple[int, tuple[int, ...]]] = {
    1: (10, (16,)),
    2: (16, (28,)),
    3: (26, (44,)),
    4: (18, (32, 32)),
    5: (24, (43, 43)),
    6: (16, (27, 27, 27, 27)),
    7: (18, (31, 31, 31, 31)),
    8: (22, (38, 38, 39, 39)),
    9: (22, (36, 36, 36, 37, 37)),
    10: (26, (43, 43, 43, 43, 44)),
}
# Where the centres of the alignment patterns lie, in rows and in columns (annex E).
_ALIGNMENT: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}
_BYTE_MODE = 0b0100
_LEVEL_M = 0b00
_FILL = (0xEC, 0x11)  # taken in turn when the text leaves room

_MASKS: tuple[Callable[[int, int], bool], ...] = (
    lambda row, column: (row + column) % 2 == 0,
    lambda row, _column: row % 2 == 0,
    lambda _row, column: column % 3 == 0,
    lambda row, column: (row + column) % 3 == 0,
    lambda row, column: (row // 2 + column // 3) % 2 == 0,
    lambda row, column: row * column % 2 + row * column % 3 == 0,
    lambda row, column: (row * column % 2 + row * column % 3) % 2 == 0,
    lambda row, column: ((row + column) % 2 + row * column % 3) % 2 == 0,
)


def encode(text: str | bytes, *, mask: int | None = None) -> Matrix:
    """The QR code of ``text`` (a string is written as UTF-8).

    ``mask`` (0 to 7) forces that mask; None takes the one with the lowest penalty.
    ``ValueError`` when the text is longer than version 10 holds (213 bytes).
    """
    if mask is not None and not 0 <= mask < len(_MASKS):
        raise ValueError("a mask is a number from 0 to 7")
    data = text.encode() if isinstance(text, str) else text
    version = _version_for(len(data))
    codewords = _interleaved(version, _data_codewords(version, data))
    grid = _Grid(version)
    grid.place(codewords)
    if mask is not None:
        return grid.masked(mask)
    return min((grid.masked(number) for number in range(len(_MASKS))), key=_penalty)


# --- the bits ---


def _length_bits(version: int) -> int:
    """How many bits say the length in byte mode."""
    return 8 if version < 10 else 16


def _version_for(length: int) -> int:
    for version, (_, blocks) in _BLOCKS.items():
        if 4 + _length_bits(version) + 8 * length <= 8 * sum(blocks):
            return version
    raise ValueError(f"{length} bytes are too many for a QR code of version 10 at level M")


def _data_codewords(version: int, data: bytes) -> list[int]:
    capacity = sum(_BLOCKS[version][1])
    bits = f"{_BYTE_MODE:04b}" + f"{len(data):0{_length_bits(version)}b}"
    bits += "".join(f"{byte:08b}" for byte in data)
    bits += "0" * min(4, 8 * capacity - len(bits))  # the terminator, shorter when full
    bits += "0" * (-len(bits) % 8)
    codewords = [int(bits[start : start + 8], 2) for start in range(0, len(bits), 8)]
    codewords += [_FILL[index % 2] for index in range(capacity - len(codewords))]
    return codewords


# --- Reed-Solomon over GF(256), with the polynomial x^8 + x^4 + x^3 + x^2 + 1 ---


def _multiply(a: int, b: int) -> int:
    product = 0
    for shift in range(7, -1, -1):
        product = (product << 1) ^ ((product >> 7) * 0x11D)
        product ^= ((b >> shift) & 1) * a
    return product


def _generator(degree: int) -> list[int]:
    """(x - 1)(x - a)...(x - a^(degree-1)), highest power first, without the leading 1."""
    coefficients = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for index in range(degree):
            coefficients[index] = _multiply(coefficients[index], root)
            if index + 1 < degree:
                coefficients[index] ^= coefficients[index + 1]
        root = _multiply(root, 2)
    return coefficients


def _remainder(data: list[int], generator: list[int]) -> list[int]:
    """The Reed-Solomon codewords of a block: what is left after dividing by the generator."""
    rest = [0] * len(generator)
    for byte in data:
        factor = byte ^ rest.pop(0)
        rest.append(0)
        rest = [value ^ _multiply(g, factor) for value, g in zip(rest, generator, strict=True)]
    return rest


def _interleaved(version: int, data: list[int]) -> list[int]:
    """All codewords in the order they are placed: the first of each block, then the second..."""
    check_length, lengths = _BLOCKS[version]
    generator = _generator(check_length)
    blocks, start = [], 0
    for length in lengths:
        blocks.append(data[start : start + length])
        start += length
    checks = [_remainder(block, generator) for block in blocks]
    result = [
        block[index] for index in range(max(lengths)) for block in blocks if index < len(block)
    ]
    result += [check[index] for index in range(check_length) for check in checks]
    return result


# --- the symbol ---


def _bch(value: int, generator: int, check_bits: int) -> int:
    """``value`` followed by the check bits of its BCH code."""
    rest = value
    for _ in range(check_bits):
        rest = (rest << 1) ^ ((rest >> (check_bits - 1)) * generator)
    return value << check_bits | rest


def _format_bits(mask: int) -> int:
    """The 15 bits that name the level and the mask."""
    return _bch(_LEVEL_M << 3 | mask, 0x537, 10) ^ 0x5412


def _version_bits(version: int) -> int:
    """The 18 bits that name the version, in versions 7 and up."""
    return _bch(version, 0x1F25, 12)


class _Grid:
    """The modules of one symbol, and which of them are function patterns."""

    def __init__(self, version: int) -> None:
        self.version = version
        self.size = 17 + 4 * version
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.function = [[False] * self.size for _ in range(self.size)]
        self._draw_timing()
        self._draw_finders()
        self._draw_alignment()
        self._draw_format(0)  # holds the places; each mask writes its own
        self._draw_version()

    def _set(self, row: int, column: int, dark: bool) -> None:
        self.dark[row][column] = dark
        self.function[row][column] = True

    def _draw_timing(self) -> None:
        for index in range(self.size):
            self._set(6, index, index % 2 == 0)
            self._set(index, 6, index % 2 == 0)

    def _draw_finders(self) -> None:
        """The three large squares, each with the light separator around it."""
        for centre_row, centre_column in ((3, 3), (3, self.size - 4), (self.size - 4, 3)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    row, column = centre_row + dy, centre_column + dx
                    if 0 <= row < self.size and 0 <= column < self.size:
                        self._set(row, column, max(abs(dy), abs(dx)) not in (2, 4))

    def _draw_alignment(self) -> None:
        centres = _ALIGNMENT[self.version]
        if not centres:
            return
        first, last = centres[0], centres[-1]
        finders = {(first, first), (first, last), (last, first)}  # where finders already are
        for centre_row in centres:
            for centre_column in centres:
                if (centre_row, centre_column) in finders:
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        dark = max(abs(dy), abs(dx)) != 1
                        self._set(centre_row + dy, centre_column + dx, dark)

    def _draw_format(self, mask: int) -> None:
        """Both copies of the format bits, and the one module that is always dark."""
        bits, size = _format_bits(mask), self.size
        first = [(0, 8), (1, 8), (2, 8), (3, 8), (4, 8), (5, 8), (7, 8), (8, 8), (8, 7)]
        first += [(8, column) for column in (5, 4, 3, 2, 1, 0)]
        second = [(8, size - 1 - index) for index in range(8)]
        second += [(size - 15 + index, 8) for index in range(8, 15)]
        for places in (first, second):
            for index, (row, column) in enumerate(places):  # the lowest bit first
                self._set(row, column, bool(bits >> index & 1))
        self._set(size - 8, 8, True)

    def _draw_version(self) -> None:
        if self.version < 7:
            return
        bits = _version_bits(self.version)
        for index in range(18):
            dark = bool(bits >> index & 1)
            near, far = index // 3, self.size - 11 + index % 3
            self._set(near, far, dark)
            self._set(far, near, dark)

    def place(self, codewords: list[int]) -> None:
        """Write the codewords, most significant bit first, along the zigzag path.

        The few modules that remain after the last codeword stay light.
        """
        bits = [bool(word >> shift & 1) for word in codewords for shift in range(7, -1, -1)]
        index = 0
        upward = True
        right = self.size - 1
        while right > 0:
            if right == 6:  # the column of the vertical timing pattern is not a pair's
                right -= 1
            rows = range(self.size - 1, -1, -1) if upward else range(self.size)
            for row in rows:
                for column in (right, right - 1):
                    if not self.function[row][column] and index < len(bits):
                        self.dark[row][column] = bits[index]
                        index += 1
            upward = not upward
            right -= 2

    def masked(self, mask: int) -> Matrix:
        """The finished symbol with this mask over the data and its number in the format bits."""
        self._draw_format(mask)
        inverts = _MASKS[mask]
        return tuple(
            tuple(
                dark != (not self.function[row][column] and inverts(row, column))
                for column, dark in enumerate(line)
            )
            for row, line in enumerate(self.dark)
        )


# --- the penalty of a mask ---


def _penalty(matrix: Matrix) -> int:
    lines = ["".join("1" if dark else "0" for dark in row) for row in matrix]
    columns = ["".join(column) for column in zip(*lines, strict=True)]
    total = sum(_run_penalty(line) + _finder_penalty(line) for line in lines + columns)
    return total + _block_penalty(matrix) + _balance_penalty(matrix)


def _run_penalty(line: str) -> int:
    """5 modules in a row of one colour cost 3, and each further one 1."""
    total, run = 0, 1
    for before, module in zip(line, line[1:] + " ", strict=True):
        if module == before:
            run += 1
            continue
        if run >= 5:
            total += run - 2
        run = 1
    return total


def _finder_penalty(line: str) -> int:
    """40 for each shape like the middle of a finder with light room beside it."""
    padded = f"0000{line}0000"
    total, start = 0, padded.find("1011101")
    while start >= 0:
        if padded[start - 4 : start] == "0000" or padded[start + 7 : start + 11] == "0000":
            total += 40
        start = padded.find("1011101", start + 1)
    return total


def _block_penalty(matrix: Matrix) -> int:
    """3 for every square of 2 by 2 in one colour, overlapping ones counted."""
    total = 0
    for upper, lower in pairwise(matrix):
        for column in range(len(upper) - 1):
            if upper[column] == upper[column + 1] == lower[column] == lower[column + 1]:
                total += 3
    return total


def _balance_penalty(matrix: Matrix) -> int:
    """10 for every full 5 % by which the share of dark modules differs from half."""
    modules = len(matrix) ** 2
    dark = sum(map(sum, matrix))
    return 10 * (abs(20 * dark - 10 * modules) // modules)
