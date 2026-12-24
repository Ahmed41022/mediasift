"""Layering rules from docs/PLAN.md 1.1."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "mediasift"
GUI_LIBRARIES = {"PySide6", "PySide2", "PyQt5", "PyQt6", "tkinter", "wx", "gi"}

# Higher layers may import lower ones, never the other way round.
LAYER = {
    "core": 0,
    "db": 1,
    "jobs": 1,
    "readers": 2,
    "hashing": 2,
    "scan": 3,
    "match": 3,
    "keeper": 4,
    "actions": 5,
    "organize": 5,
    "importer": 5,
    "report": 5,
    "api": 6,
    "cli": 7,
    "gui": 7,
    "web": 7,
}
INTERFACES = {"cli", "gui", "web"}
INTERFACE_MAY_USE = {"api", "core"}
# The window runs the phone page's server, which is an interface of its own.
EXCEPTIONS = {("gui", "web")}

FILES = sorted(SRC.rglob("*.py"))


def part_of(path: Path) -> str:
    return path.relative_to(SRC).parts[0].removesuffix(".py")


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.level == 0, f"{path}: use absolute imports"
            found.add(node.module)
            if node.module == "mediasift":
                found.update(f"mediasift.{alias.name}" for alias in node.names)
    return found


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.relative_to(SRC).as_posix())
def test_layering(path: Path) -> None:
    part = part_of(path)
    if part in {"__init__", "__main__"}:
        return
    assert part in LAYER, f"add {part} to LAYER"
    for name in imports(path):
        top = name.split(".")[0]
        assert part == "gui" or top not in GUI_LIBRARIES, f"{path}: GUI import {name}"
        if top != "mediasift" or "." not in name:
            continue
        target = name.split(".")[1]
        if target not in LAYER or target == part or (part, target) in EXCEPTIONS:
            continue
        assert LAYER[target] < LAYER[part], f"{path}: {part} must not import {target}"
        if part in INTERFACES:
            assert target in INTERFACE_MAY_USE, f"{path}: interfaces use mediasift.api only"


STARTS_PROGRAMS = {
    "subprocess": {"run", "Popen", "call", "check_call", "check_output"},
    "os": {"posix_spawn", "posix_spawnp"},
}
# These cannot be given an environment, or not in a way this test could see.
NEVER_USED = {
    "subprocess": {"getoutput", "getstatusoutput"},
    "os": {"system", "popen", "startfile"},
}


def unclean_starts(tree: ast.AST) -> list[str]:
    """Programs that ``tree`` starts without ``env=child_environment()``, by line."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            found.append(f"line {node.lineno}: write subprocess.run, so that this test sees it")
        if isinstance(node, ast.Name) and node.id == "QProcess":
            found.append(f"line {node.lineno}: QProcess")
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner, name = ast.unparse(node.func.value), node.func.attr
        given = [ast.unparse(k.value) for k in node.keywords if k.arg == "env"]
        if name in NEVER_USED.get(owner, ()) or (owner == "os" and name.startswith("spawn")):
            found.append(f"line {node.lineno}: {owner}.{name}")
        if name in STARTS_PROGRAMS.get(owner, ()) and given != ["child_environment()"]:
            found.append(f"line {node.lineno}: {owner}.{name} without env=child_environment()")
    return found


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.relative_to(SRC).as_posix())
def test_programs_are_started_with_a_clean_environment(path: Path) -> None:
    """In the packaged program ffmpeg would otherwise load our libraries (``core.bundle``)."""
    assert unclean_starts(ast.parse(path.read_text(encoding="utf-8"))) == []


@pytest.mark.parametrize(
    "code",
    [
        "subprocess.run(['ffmpeg'])",
        "subprocess.Popen(['ffmpeg'], env=os.environ)",
        "from subprocess import run",
        "os.system('ffmpeg')",
        "os.spawnv(os.P_WAIT, 'ffmpeg', [])",
        "QProcess().start('ffmpeg')",
    ],
)
def test_an_unclean_start_is_noticed(code: str) -> None:
    assert unclean_starts(ast.parse(code))


def test_somewhere_programs_are_started() -> None:
    """Else the test above could look for the wrong thing."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in FILES)
    assert text.count("env=child_environment()") >= 4
