"""The number and its word in a line of the command line."""

from __future__ import annotations

import pytest

from mediasift.cli.wording import counted, either


@pytest.mark.parametrize(
    ("number", "said"), [(0, "0 files"), (1, "1 file"), (2, "2 files"), (11, "11 files")]
)
def test_only_one_takes_the_singular(number: int, said: str) -> None:
    assert counted(number, "file") == said


def test_words_that_do_not_just_take_an_s() -> None:
    assert counted(1, "copy", "copies") == "1 copy" and counted(3, "copy", "copies") == "3 copies"
    assert either(1, "was", "were") == "was" and either(0, "was", "were") == "were"
