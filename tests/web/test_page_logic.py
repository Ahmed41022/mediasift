"""The logic of the phone page, run with node: what the page decides without a screen."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mediasift.web import routes

NODE = shutil.which("node")
STATIC = Path(routes.__file__).parent / "static"
TESTS = Path(__file__).parent / "page" / "logic.test.mjs"

# Without node these are skipped, but never on the CI machines, which all have it.
requires_node = pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"), reason="node is not installed"
)


def node(*arguments: str, folder: Path) -> str:
    assert NODE is not None, "the CI machine has no node: the page is not tested"
    done = subprocess.run(
        [NODE, *arguments],
        cwd=folder,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@requires_node
def test_the_logic_of_the_page(tmp_path: Path) -> None:
    # ``.mjs``, so that node takes them for modules as a browser does.
    shutil.copyfile(STATIC / "logic.js", tmp_path / "logic.mjs")
    shutil.copyfile(STATIC / "strings.json", tmp_path / "strings.json")
    shutil.copyfile(TESTS, tmp_path / TESTS.name)
    out = node("--test", "--test-reporter=tap", TESTS.name, folder=tmp_path)
    written = len(re.findall(r"^test\(", TESTS.read_text(encoding="utf-8"), re.MULTILINE))
    assert f"# pass {written}\n" in out, out


@requires_node
@pytest.mark.parametrize("name", ["app.js", "logic.js"])
def test_the_scripts_of_the_page_can_be_read(name: str, tmp_path: Path) -> None:
    copy = tmp_path / Path(name).with_suffix(".mjs")
    shutil.copyfile(STATIC / name, copy)
    node("--check", copy.name, folder=tmp_path)
