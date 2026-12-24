"""The QR encoder, read back by a small decoder written from ISO/IEC 18004.

The decoder has its own tables, typed from the standard, and its own arithmetic: it shares no
code with the encoder. It reads the format bits, finds the function patterns, takes the mask
away, reads the codewords along the path of the standard, checks that every Reed-Solomon
syndrome is zero and reads the text.
"""

from __future__ import annotations

import random

import pytest

from mediasift.gui.phone import qr

Matrix = qr.Matrix

# Table C.1, level M, masks 0 to 7.
FORMATS = (
    "101010000010010",
    "101000100100101",
    "101111001111100",
    "101101101001011",
    "100010111111001",
    "100000011001110",
    "100111110010111",
    "100101010100000",
)
# Table D.1.
VERSIONS = {
    7: "000111110010010100",
    8: "001000010110111100",
    9: "001001101010011001",
    10: "001010010011010011",
}
# Table 9, level M: (blocks, total codewords, data codewords) for each group of blocks.
BLOCKS = {
    1: [(1, 26, 16)],
    2: [(1, 44, 28)],
    3: [(1, 70, 44)],
    4: [(2, 50, 32)],
    5: [(2, 67, 43)],
    6: [(4, 43, 27)],
    7: [(4, 49, 31)],
    8: [(2, 60, 38), (2, 61, 39)],
    9: [(3, 58, 36), (2, 59, 37)],
    10: [(4, 69, 43), (1, 70, 44)],
}
# Table E.1.
ALIGNMENT = {
    2: [18],
    3: [22],
    4: [26],
    5: [30],
    6: [34],
    7: [22, 38],
    8: [24, 42],
    9: [26, 46],
    10: [28, 50],
}
# Table 7: the most bytes of byte mode at level M.
CAPACITY = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213]

EXP = [1] * 512
LOG = [0] * 256
_value = 1
for _power in range(255):
    EXP[_power] = EXP[_power + 255] = _value
    LOG[_value] = _power
    _value <<= 1
    if _value & 0x100:
        _value ^= 0x11D


def read_format(matrix: Matrix) -> tuple[str, str]:
    """Both copies of the format bits, the highest bit first (figure 25)."""
    size = len(matrix)
    first = [(8, c) for c in (0, 1, 2, 3, 4, 5, 7, 8)] + [(r, 8) for r in (7, 5, 4, 3, 2, 1, 0)]
    second = [(size - 1 - i, 8) for i in range(7)] + [(8, size - 8 + i) for i in range(8)]
    one, two = (
        "".join("1" if matrix[r][c] else "0" for r, c in places) for places in (first, second)
    )
    return one, two


def is_function(version: int, row: int, column: int) -> bool:
    size = 17 + 4 * version
    if row == 6 or column == 6:
        return True
    top, left = row <= 8, column <= 8
    if (top and left) or (top and column >= size - 8) or (left and row >= size - 8):
        return True
    if version >= 7 and (
        (row <= 5 and size - 11 <= column < size - 8)
        or (column <= 5 and size - 11 <= row < size - 8)
    ):
        return True
    centres = [6, *ALIGNMENT.get(version, [])]
    last = centres[-1]
    for centre_row in centres:
        for centre_column in centres:
            if (centre_row, centre_column) in ((6, 6), (6, last), (last, 6)):
                continue
            if abs(row - centre_row) <= 2 and abs(column - centre_column) <= 2:
                return True
    return False


def masked(mask: int, i: int, j: int) -> bool:
    """Table 10: ``i`` is the row, ``j`` the column."""
    conditions = [
        (i + j) % 2,
        i % 2,
        j % 3,
        (i + j) % 3,
        (i // 2 + j // 3) % 2,
        (i * j) % 2 + (i * j) % 3,
        ((i * j) % 2 + (i * j) % 3) % 2,
        ((i + j) % 2 + (i * j) % 3) % 2,
    ]
    return conditions[mask] == 0


def data_bits(matrix: Matrix, version: int, mask: int) -> list[int]:
    size = len(matrix)
    columns = [c for c in range(size - 1, -1, -1) if c != 6]
    bits = []
    for number in range(len(columns) // 2):
        pair = columns[2 * number : 2 * number + 2]
        rows = range(size - 1, -1, -1) if number % 2 == 0 else range(size)
        for row in rows:
            for column in pair:
                if not is_function(version, row, column):
                    bits.append(int(matrix[row][column] ^ masked(mask, row, column)))
    return bits


def syndromes(block: list[int], checks: int) -> list[int]:
    """The block's polynomial at a^0 .. a^(checks-1): all zero when nothing is wrong."""
    result = []
    for power in range(checks):
        total = 0
        for word in block:
            total = (EXP[LOG[total] + power] if total else 0) ^ word
        result.append(total)
    return result


def decode(matrix: Matrix) -> tuple[bytes, int, int]:
    """The bytes of the symbol, its version and its mask."""
    size = len(matrix)
    assert all(len(row) == size for row in matrix)
    version = (size - 17) // 4
    assert 17 + 4 * version == size and 1 <= version <= 10
    one, two = read_format(matrix)
    assert one == two, "the two copies of the format bits differ"
    mask = FORMATS.index(one)

    bits = data_bits(matrix, version, mask)
    groups = BLOCKS[version]
    lengths = [(total, data) for count, total, data in groups for _ in range(count)]
    total_words = sum(total for total, _ in lengths)
    assert len(bits) - 8 * total_words in (0, 7)  # table 1: the remainder bits
    assert not any(bits[8 * total_words :])
    words = [int("".join(map(str, bits[8 * i : 8 * i + 8])), 2) for i in range(total_words)]

    blocks: list[list[int]] = [[] for _ in lengths]
    stream = iter(words)
    for index in range(max(data for _, data in lengths)):
        for block, (_, data) in zip(blocks, lengths, strict=True):
            if index < data:
                block.append(next(stream))
    checks = lengths[0][0] - lengths[0][1]
    for _ in range(checks):
        for block in blocks:
            block.append(next(stream))
    for block in blocks:
        assert syndromes(block, checks) == [0] * checks

    data_words = [w for block, (_, data) in zip(blocks, lengths, strict=True) for w in block[:data]]
    text = "".join(f"{word:08b}" for word in data_words)
    assert text[:4] == "0100", "not byte mode"
    length_bits = 8 if version <= 9 else 16
    length = int(text[4 : 4 + length_bits], 2)
    start = 4 + length_bits
    payload = bytes(int(text[start + 8 * i : start + 8 * i + 8], 2) for i in range(length))
    end = start + 8 * length
    rest = text[end:]
    terminator = min(4, len(rest))
    padded = end + terminator + (-(end + terminator) % 8)
    assert set(text[end:padded]) <= {"0"}
    fill = data_words[padded // 8 :]
    assert fill == [(0xEC, 0x11)[i % 2] for i in range(len(fill))]
    return payload, version, mask


def random_bytes(length: int, seed: int) -> bytes:
    source = random.Random(seed)
    return bytes(source.randrange(256) for _ in range(length))


@pytest.mark.parametrize("version", range(1, 11))
def test_every_version_and_mask_reads_back(version: int) -> None:
    shortest = 1 if version == 1 else CAPACITY[version - 2] + 1
    longest = CAPACITY[version - 1]
    source = random.Random(version)
    for length in (shortest, longest, source.randint(shortest, longest)):
        for mask in range(8):
            data = random_bytes(length, 1000 * version + 10 * length + mask)
            assert decode(qr.encode(data, mask=mask)) == (data, version, mask)


def test_random_texts_read_back_with_the_mask_chosen() -> None:
    source = random.Random(5)
    letters = "abcXYZ 0123456789:/#.-éط€😀"
    for _ in range(40):
        text = "".join(source.choice(letters) for _ in range(source.randrange(40)))
        payload, _, _ = decode(qr.encode(text))
        assert payload == text.encode()


def test_a_link_of_the_page_is_a_small_symbol() -> None:
    link = "http://192.168.100.200:65535/#K7MP4XQ2"
    matrix = qr.encode(link)
    assert decode(matrix)[0] == link.encode()
    assert len(matrix) == 29  # version 3


def test_too_long_a_text_and_an_unknown_mask_are_refused() -> None:
    assert len(qr.encode(b"x" * 213)) == 57
    with pytest.raises(ValueError):
        qr.encode(b"x" * 214)
    with pytest.raises(ValueError):
        qr.encode("x", mask=8)


def test_format_and_version_bits_are_those_of_the_standard() -> None:
    assert [f"{qr._format_bits(mask):015b}" for mask in range(8)] == list(FORMATS)
    assert {v: f"{qr._version_bits(v):018b}" for v in range(7, 11)} == VERSIONS


@pytest.mark.parametrize("version", range(7, 11))
def test_the_version_bits_are_in_both_places(version: int) -> None:
    matrix = qr.encode(b"v" * CAPACITY[version - 1])
    size = len(matrix)
    value = int(VERSIONS[version], 2)
    for index in range(18):
        dark = bool(value >> index & 1)
        a, b = size - 11 + index % 3, index // 3
        assert matrix[b][a] == dark and matrix[a][b] == dark


FINDER = ("1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111")
ALIGN = ("11111", "10001", "10101", "10001", "11111")


def part(matrix: Matrix, top: int, left: int, height: int, width: int) -> tuple[str, ...]:
    return tuple(
        "".join("1" if m else "0" for m in row[left : left + width])
        for row in matrix[top : top + height]
    )


@pytest.mark.parametrize("version", range(1, 11))
def test_the_function_patterns_are_where_they_belong(version: int) -> None:
    matrix = qr.encode(b"p" * CAPACITY[version - 1])
    size = len(matrix)
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        assert part(matrix, top, left, 7, 7) == FINDER
    # the separators around the finders are light
    assert not any(matrix[7][c] or matrix[c][7] for c in range(8))
    assert not any(matrix[7][size - 1 - c] or matrix[size - 1 - c][7] for c in range(8))
    assert not any(matrix[c][size - 8] or matrix[size - 8][c] for c in range(8))
    for index in range(8, size - 8):
        assert matrix[6][index] == matrix[index][6] == (index % 2 == 0)
    assert matrix[size - 8][8]  # the dark module
    centres = [6, *ALIGNMENT.get(version, [])]
    last = centres[-1]
    for row in centres:
        for column in centres:
            if (row, column) not in ((6, 6), (6, last), (last, 6)) and version > 1:
                assert part(matrix, row - 2, column - 2, 5, 5) == ALIGN


def test_the_mask_with_the_lowest_penalty_is_taken() -> None:
    data = b"http://10.0.0.7:8765/#ABCD2345"
    penalties = [qr._penalty(qr.encode(data, mask=mask)) for mask in range(8)]
    assert qr.encode(data) == qr.encode(data, mask=penalties.index(min(penalties)))


def test_the_four_penalties() -> None:
    assert qr._run_penalty("1111100000000") == 3 + 6
    assert qr._run_penalty("10101") == 0
    assert qr._finder_penalty("1011101") == 40  # the quiet zone is light room
    assert qr._finder_penalty("11" + "1011101" + "11") == 0
    assert qr._finder_penalty("1" + "1011101" + "0000" + "1") == 40
    square = ((True, True, False), (True, True, False), (False, False, True))
    assert qr._block_penalty(square) == 3
    all_dark = ((True,) * 4,) * 4
    assert qr._balance_penalty(all_dark) == 100
    assert qr._balance_penalty(((True, False), (False, True))) == 0
