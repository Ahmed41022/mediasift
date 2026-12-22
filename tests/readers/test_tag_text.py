"""Telling tags read in the wrong character set from tags that are right."""

from __future__ import annotations

import pytest

from mediasift.readers import suggest_tag_text

ARABIC = [
    "فيروز",
    "أم كلثوم",
    "عمرو دياب",
    "عبد الحليم حافظ",
    "إنتَ عُمْرِي",
    "كل ده كان ليه؟",
    "محمد منير - شبابيك",
    "01. زهرة المدائن",
    "Fairuz - فيروز (Live)",
]

RIGHT_TEXT = [
    "",
    "Blue Train",
    "فيروز",
    "Ýfirlit",
    # Half one thing, half the other: doubt
    "Beyoncé ÝíÑæÒ",
    # French
    "Été",
    "Éléonore à côté de la fenêtre",
    "Ça plane pour moi",
    "Où ça ? « Là »",
    "Beyoncé",
    "Noël à Paris",
    "Déjà vu",
    # German
    "Über den Wölken",
    "Straße «ß»",
    "Äußerst schön",
    "Ärzte",
    # Spanish
    "¿Qué pasó mañana?",
    "¡Ñandú!",
    "Corazón Partío",
    # Turkish
    "Şımarık",
    "Gülümse Çocuğum",
    "Öz",
    # Portuguese
    "Coração Vagabundo",
    "São João",
    "Água de Beber",
    "Três Irmãs",
    # Nordic and others
    "Ænima",
    "Æ Ø Å",
    "Sigur Rós - Ágætis byrjun",
    "Mötley Crüe",
    "ÅÅÅ",
    "½ × ¾ = °C",
    "Żółć",
    "Дорогой длинною",
    "東京",
    "“Quotes” – and… €5™",
]


@pytest.mark.parametrize("text", ARABIC)
def test_arabic_read_as_latin_is_repaired(text: str) -> None:
    # Marks outside Windows-1256 cannot have been in such a file.
    data = text.encode("cp1256")
    assert suggest_tag_text(data.decode("latin-1")) == text
    as_windows = "".join(bytes([b]).decode("cp1252", errors="ignore") or chr(b) for b in data)
    assert suggest_tag_text(as_windows) == text


@pytest.mark.parametrize(
    "text",
    ["فيروز", "أم كلثوم", "Beyoncé", "Über", "Ça plane", "Şımarık", "São João", "Дорогой", "東京"],
)
def test_utf8_read_as_latin_is_repaired(text: str) -> None:
    data = text.encode("utf-8")
    assert suggest_tag_text(data.decode("latin-1")) == text
    as_windows = "".join(bytes([b]).decode("cp1252", errors="ignore") or chr(b) for b in data)
    assert suggest_tag_text(as_windows) == text


@pytest.mark.parametrize("text", RIGHT_TEXT)
def test_right_text_is_left_alone(text: str) -> None:
    assert suggest_tag_text(text) is None


def test_the_usual_sight_of_old_arabic_mp3s() -> None:
    assert suggest_tag_text("ÝíÑæÒ") == "فيروز"
