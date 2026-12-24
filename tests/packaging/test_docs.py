"""The documentation must not promise what is not there: links, commands, options and pictures.

The commands and options are read from the program itself, so a renamed option fails here.
"""

from __future__ import annotations

import re
import shlex
import subprocess
import zlib
from pathlib import Path

import click
import pytest

from mediasift.cli.main import cli

ROOT = Path(__file__).resolve().parents[2]
DOCS = sorted(
    [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *(ROOT / "docs").rglob("*.md")],
)
# The plan, the notes of licences and the list of manual tests are the owner's working papers.
OWNERS = ("PLAN.md", "licences.md", "manual-tests.md")
USER_DOCS = [path for path in DOCS if path.name not in OWNERS]
MB = 1_000_000

LINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\]]*\])*)\]\(([^)\s]+)\)")
FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
INLINE = re.compile(r"`([^`\n]+)`")
# Commands that another branch adds; they are looked at once the program has them.
NOT_YET = () if "doctor" in cli.commands else ("doctor",)


def ids(paths: list[Path]) -> list[str]:
    return [path.relative_to(ROOT).as_posix() for path in paths]


def anchors(path: Path) -> set[str]:
    """The names GitHub gives the headings of a file."""
    text = FENCE.sub("", path.read_text(encoding="utf-8"))
    headings = re.findall(r"^#{1,6} +(.+?) *$", text, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("path", DOCS, ids=ids(DOCS))
def test_links_and_pictures_exist(path: Path) -> None:
    text = FENCE.sub("", path.read_text(encoding="utf-8"))
    for picture, label, target in LINK.findall(text):
        if re.match(r"[a-z]+:", target):
            assert target.startswith("https://"), f"{target}: only https links"
            continue
        name, _, anchor = target.partition("#")
        found = (path.parent / name).resolve() if name else path
        assert found.exists(), f"{target} does not exist"
        if anchor:
            assert anchor in anchors(found), f"no heading {anchor} in {name or path.name}"
        if picture:
            assert len(label.split()) >= 5, f"{target}: say what the picture shows"


def commands_written(path: Path) -> list[tuple[str, list[str]]]:
    """Every ``mediasift ...`` written as code, with its words."""
    text = path.read_text(encoding="utf-8")
    code = [line for block in FENCE.findall(text) for line in block.splitlines()[1:-1]]
    code += INLINE.findall(FENCE.sub("", text))
    found = []
    for line in code:
        match = re.match(
            r"(?:\./)?(mediasift|MediaSift-<version>\S*\.AppImage) +(.*)", line.strip()
        )
        if match is None:
            continue
        lexer = shlex.shlex(match.group(2), posix=True)
        lexer.whitespace_split, lexer.commenters, lexer.escape = True, "#", ""
        found.append((line.strip(), list(lexer)))
    return found


def options_of(command: click.Command) -> dict[str, click.Parameter]:
    context = click.Context(command)
    found = {name: p for p in command.get_params(context) for name in (*p.opts, *p.secondary_opts)}
    return found


def walk(words: list[str]) -> None:
    """Follow the words through the program as click would, and fail on an unknown one."""
    command: click.Command = cli
    options = options_of(cli)
    rest = iter(words)
    for word in rest:
        if word in ("<command>", "..."):
            return
        if word.startswith("-") and len(word) > 1:
            name, equals, _ = word.partition("=")
            assert name in options, f"no option {name} of {command.name}"
            option = options[name]
            if isinstance(option, click.Option) and not (option.is_flag or option.count or equals):
                for _ in range(option.nargs):
                    next(rest, None)
        elif isinstance(command, click.Group):
            if word in NOT_YET:
                return
            assert word in command.commands, f"no command {word}"
            command = command.commands[word]
            options = options_of(command)


@pytest.mark.parametrize("path", USER_DOCS, ids=ids(USER_DOCS))
def test_commands_and_options_exist(path: Path) -> None:
    for line, words in commands_written(path):
        try:
            walk(words)
        except AssertionError as exc:
            raise AssertionError(f"{line!r}: {exc}") from exc


def all_options(command: click.Command) -> set[str]:
    found = set(options_of(command))
    if isinstance(command, click.Group):
        for below in command.commands.values():
            found |= all_options(below)
    return found


@pytest.mark.parametrize("path", sorted((ROOT / "docs" / "guide").glob("*.md")), ids=str)
def test_options_named_on_their_own_exist(path: Path) -> None:
    text = FENCE.sub("", path.read_text(encoding="utf-8"))
    known = all_options(cli) | {"--appimage-extract-and-run"}
    if NOT_YET:
        known.add("--window")
    for code in INLINE.findall(text):
        if code.startswith("--"):
            assert code.split()[0] in known, f"no command has {code}"


def test_every_command_is_in_the_guide() -> None:
    written = " ".join(
        " ".join(words) for path in USER_DOCS for _, words in commands_written(path)
    ).split()
    assert not set(cli.commands) - set(written)


def test_pictures_are_small_and_used() -> None:
    pictures = sorted((ROOT / "docs" / "images").glob("*.png"))
    assert pictures
    assert sum(picture.stat().st_size for picture in pictures) < MB
    text = "".join(path.read_text(encoding="utf-8") for path in DOCS)
    for picture in pictures:
        head = picture.read_bytes()[:24]
        assert int.from_bytes(head[16:20], "big") <= 1280, f"{picture.name} is too wide"
        assert f"images/{picture.name})" in text, f"{picture.name} is not shown anywhere"


def test_the_readme_stays_short() -> None:
    assert len((ROOT / "README.md").read_text(encoding="utf-8").splitlines()) <= 160


def test_the_repository_stays_small() -> None:
    """What a clone downloads: the tracked files and the new ones, compressed as git does."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0:
        pytest.skip("not a git checkout, as in a source package")
    files = [ROOT / name for name in listed.stdout.decode("utf-8").split("\0") if name]
    assert sum(len(zlib.compress(file.read_bytes())) for file in files if file.is_file()) < 5 * MB
