"""The string helper every visible text goes through."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from mediasift.gui import i18n


@pytest.fixture
def pirate() -> Iterator[None]:
    i18n.register("xx", {"Scan": "Search the hold", "{count} files": "{count} barrels"})
    yield
    i18n._catalogs.pop("xx", None)


def test_english_is_the_text_itself() -> None:
    assert i18n.tr("Scan") == "Scan"
    assert i18n.tr("{count} files", count=3) == "3 files"
    assert i18n.language() == i18n.ENGLISH and not i18n.is_right_to_left()


@pytest.mark.usefixtures("pirate")
def test_a_registered_language_is_used_and_falls_back() -> None:
    i18n.set_language("xx")
    assert i18n.tr("Scan") == "Search the hold"
    assert i18n.tr("{count} files", count=2) == "2 barrels"
    assert i18n.tr("Not translated") == "Not translated"
    assert "xx" in i18n.languages() and i18n.languages()[0] == i18n.ENGLISH


def test_unknown_language_is_refused() -> None:
    with pytest.raises(ValueError):
        i18n.set_language("zz")
    assert i18n.language() == i18n.ENGLISH


def test_right_to_left_languages() -> None:
    assert i18n.is_right_to_left("ar") and not i18n.is_right_to_left("en")
