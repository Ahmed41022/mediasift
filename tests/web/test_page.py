"""The files of the phone page: what they say, what they must never do, and that they fit
what the server answers.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from mediasift import api
from mediasift.web import routes
from tests.web.support import Desk

STATIC = Path(routes.__file__).parent / "static"
SCRIPTS = ("app.js", "logic.js")
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
LARGEST = 100 * 1024

FORBIDDEN = (
    "innerHTML",
    "outerHTML",
    "insertAdjacent",
    "document.write",
    "createContextualFragment",
    "DOMParser",
    "srcdoc",
    "eval(",
    "new Function",
    'setAttribute("style"',
    'setAttribute("on',
    "localStorage",
    "sessionStorage",
    "indexedDB",
    "serviceWorker",
    "caches.",
    "document.cookie",
    "sendBeacon",
    "WebSocket",
    "EventSource",
    "XMLHttpRequest",
    "javascript:",
)


def text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def script() -> str:
    return "\n".join(text(name) for name in SCRIPTS)


def strings() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = json.loads(text("strings.json"))
    return found


def names_in(sentence: str) -> set[str]:
    return set(re.findall(r"\{[^}]*\}", sentence))


def test_both_languages_say_the_same_things_with_the_same_names() -> None:
    english, arabic = strings()["en"], strings()["ar"]
    assert set(strings()) == {"en", "ar"}
    assert english.keys() == arabic.keys()
    for key in english:
        assert names_in(english[key]) == names_in(arabic[key]), key
        assert english[key].strip() and arabic[key].strip(), key


def test_every_string_is_used_and_every_used_string_is_there() -> None:
    """A key is written as ``group.name``; nothing else in the page is quoted that way."""
    used = set(re.findall(r'"([a-z]+\.[a-z_0-9]+)"', script()))
    used |= set(re.findall(r'data-(?:text|label)="([^"]+)"', text("index.html")))
    assert used == set(strings()["en"])


def test_the_page_has_every_element_the_script_asks_for() -> None:
    present = re.findall(r'\bid="([^"]+)"', text("index.html"))
    assert len(present) == len(set(present))
    app = text("app.js")
    asked = set(re.findall(r'(?:byId|press)\("([^"]+)"', app))
    for listed in re.findall(r"for \(const (?:id|choice) of \[([^\]]*)\]\)", app):
        asked |= set(re.findall(r'"([^"]+)"', listed))
    assert len(asked) > 30
    assert asked <= set(present), asked - set(present)


def test_the_page_names_every_kind_of_group() -> None:
    block = re.search(r"KIND_KEYS = \{(.*?)\};", text("logic.js"), re.DOTALL)
    assert block is not None
    assert tuple(re.findall(r'^\s*(\w+): "kind\.\1",$', block[1], re.MULTILINE)) == api.KINDS


@pytest.mark.parametrize("name", [path.name for path in sorted(STATIC.iterdir())])
def test_nothing_in_the_page_can_run_text_or_keep_or_send_it(name: str) -> None:
    content = text(name)
    for word in FORBIDDEN:
        assert word not in content, word
    addresses = content.replace(SVG_NAMESPACE, "") if name == "icon.svg" else content
    assert not re.search(r"(?i)\b(?:https?|wss?|ftp|data):", addresses)
    assert not re.search(r"""(?:src|href|action)\s*=\s*["']//|url\(|@import""", content)


def test_the_page_has_no_script_or_style_of_its_own() -> None:
    """The policy of the server would refuse them."""
    page = text("index.html")
    assert re.findall(r"<script\b[^>]*>.*?</script>", page, re.DOTALL) == [
        '<script type="module" src="/app.js"></script>'
    ]
    assert not re.search(r"<style\b|\sstyle\s*=|\son[a-z]+\s*=", page, re.IGNORECASE)
    assert "user-scalable" not in page and "maximum-scale" not in page


def test_the_page_is_small_and_all_of_it_is_served() -> None:
    files = sorted(path.name for path in STATIC.iterdir())
    assert sorted(name for name, _ in routes.PAGE.values()) == files
    assert sum((STATIC / name).stat().st_size for name in files) < LARGEST


def test_the_scripts_import_only_what_the_server_gives() -> None:
    imported = re.findall(r'\bfrom\s+"([^"]+)"|\bimport\(\s*"([^"]+)"', script())
    assert imported == [("./logic.js", "")]
    assert "/logic.js" in routes.PAGE


def luminance(colour: str) -> float:
    parts = [int(colour[at : at + 2], 16) / 255 for at in (1, 3, 5)]
    red, green, blue = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def test_text_can_be_read_in_light_and_dark() -> None:
    blocks = re.findall(r":root \{(.*?)\}", text("app.css"), re.DOTALL)
    assert len(blocks) == 2
    for block in blocks:
        colour = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", block))
        pairs = [
            ("text", "ground"),
            ("text", "panel"),
            ("quiet", "ground"),
            ("remove", "ground"),
            ("ground", "text"),
            ("on-accent", "accent"),
            ("on-keep", "keep"),
            ("on-remove", "remove"),
        ]
        for ink, paper in pairs:
            light, dark = sorted((luminance(colour[ink]), luminance(colour[paper])), reverse=True)
            assert (light + 0.05) / (dark + 0.05) >= 4.5, (ink, paper)


def fields_read(pattern: str) -> set[str]:
    return set(re.findall(pattern, script()))


def test_the_page_reads_only_what_the_server_sends(shared_desk: Desk) -> None:
    """A name that is spelt differently on one side would show up as a blank on a phone."""
    phone = shared_desk.as_new().phone()
    state: Any = phone.get("/api/state").json
    page: Any = phone.get("/api/groups?kind=exact").json
    group = page["groups"][0]

    members = fields_read(r"\bmember\.(\w+)")
    assert members >= {"name", "folder", "decision", "by", "reason", "same_as", "type"}
    assert members <= set(group["members"][0]), members - set(group["members"][0])

    groups = fields_read(r"\bdata\.(id|kind|count|from|undo|members|reclaimable)\b")
    assert groups == set(group)
    assert {"groups", "next"} == set(page)

    kinds = fields_read(r"\bkind\.(remove_\w+|reclaimable|groups|decided)\b")
    assert kinds <= set(state["kinds"][0])


def test_the_page_is_given_in_the_language_of_the_pc(shared_desk: Desk) -> None:
    desk = shared_desk.as_new()
    desk.server.set_language("ar")
    stranger = desk.stranger()
    assert b'<html lang="ar" dir="rtl">' in stranger.get("/").body
    module = stranger.get("/logic.js")
    assert module.status == 200
    assert module.headers["Content-Type"] == "text/javascript; charset=utf-8"
    assert module.body == (STATIC / "logic.js").read_bytes()
