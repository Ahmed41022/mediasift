"""The whole list of what the phone page can be asked for."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from mediasift.web import routes
from mediasift.web.routes import in_language

# A second copy on purpose. Whoever adds an address must add it here too, and think about
# whether a stranger, or a paired phone, may have it (docs/PLAN.md: "can only write decisions").
PAGE = {"/", "/app.js", "/logic.js", "/app.css", "/strings.json", "/icon.svg"}
WITHOUT_PAIRING = {("POST", "/api/pair")}
PAIRED = {
    ("POST", "/api/leave"),
    ("GET", "/api/state"),
    ("GET", "/api/groups"),
    ("GET", "/api/groups/{id}"),
    ("POST", "/api/groups/{id}/decisions"),
    ("POST", "/api/groups/{id}/undo"),
    ("GET", "/api/groups/{id}/files/{id}/picture"),
}
LIBRARY_CALLS = {
    # reading
    "open",
    "group",
    "group_member",
    "list_groups",
    "count_groups",
    "decision_tally",
    "list_roots",
    # writing
    "decide_many",
    "restore_decisions",
}


def test_there_is_no_route_that_is_not_listed_here() -> None:
    assert set(routes.PAGE) == PAGE
    assert {routes.PAIR} == WITHOUT_PAIRING
    listed = [(route.method, route.path) for route in routes.ROUTES]
    assert len(listed) == len(set(listed)) and set(listed) == PAIRED


def test_the_web_package_calls_nothing_else_of_the_library() -> None:
    """Every method called on something named ``library`` or ``Library`` is on the list."""
    called = set()
    for path in Path(routes.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in {"library", "Library"}
            ):
                called.add(node.attr)
    assert called == LIBRARY_CALLS


@pytest.mark.parametrize(
    "path",
    [
        "/api/groups/0",
        "/api/groups/01",
        "/api/groups/-1",
        "/api/groups/1.0",
        "/api/groups/",
        "/api/groups/1/",
        "/api/groups/1/files/2/picture/3",
        "/api/groups/" + "9" * 19,
        "/api/groups/١",
        "/api/state\n",
    ],
)
def test_only_plain_numbers_are_ids(path: str) -> None:
    assert all(route.ids("GET", path) is None for route in routes.ROUTES)


def test_the_page_says_its_language_and_direction() -> None:
    page = b'<!doctype html>\n<HTML class="x" lang="en">\n<body>&lt;html&gt; <html></body>'
    assert in_language(page, "ar").count(b'<html lang="ar" dir="rtl">') == 1
    assert b'<html lang="pt-BR" dir="ltr">' in in_language(page, "pt-BR")
