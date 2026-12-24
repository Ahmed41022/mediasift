"""``packaging/wheel.py``: the pinned tools and the checks of the Python packages."""

from __future__ import annotations

import re
import tarfile
import zipfile
from pathlib import Path

import pytest

from tests.packaging.support import load_script

wheel = load_script("wheel")


def _zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path


def test_every_build_tool_is_pinned_with_its_hash(tmp_path) -> None:
    file = tmp_path / "tools.txt"
    assert wheel.main(["tools", str(file)]) == 0
    lines = file.read_text(encoding="utf-8").splitlines()
    pinned = re.compile(r"[a-z-]+==[0-9.]+ --hash=sha256:[0-9a-f]{64}")
    assert all(pinned.fullmatch(line) for line in lines), lines
    assert {"build", "hatchling"} <= {line.split("==")[0] for line in lines}


def test_wheels_with_other_content_are_told_apart(tmp_path) -> None:
    one = _zip(tmp_path / "one.whl", {"a.py": "1", "b.py": "2", "c.py": "3"})
    same = _zip(tmp_path / "same.whl", {"c.py": "3", "b.py": "2", "a.py": "1"})
    other = _zip(tmp_path / "other.whl", {"a.py": "1", "b.py": "changed", "d.py": "4"})
    assert wheel.different_members(one, same) == []
    assert wheel.different_members(one, other) == ["b.py", "c.py", "d.py"]


@pytest.mark.parametrize("sdist_lacks_a_file", [False, True])
def test_a_wheel_from_the_sdist_must_be_the_same(sdist_lacks_a_file, tmp_path, monkeypatch) -> None:
    """With a stand-in for the build tool: the wheel from the sdist may lack a file."""
    version = wheel.release_check.source_version(wheel.ROOT)
    built = []

    def make(kind: str, source: Path, out: Path) -> None:
        built.append((kind, source != wheel.ROOT))
        files = {"mediasift/a.py": "a", "mediasift/b.py": "b"}
        if kind == "--sdist":
            with tarfile.open(out / f"mediasift-{version}.tar.gz", "w:gz") as archive:
                archive.add(__file__, f"mediasift-{version}/pyproject.toml")
            return
        if source != wheel.ROOT and sdist_lacks_a_file:
            del files["mediasift/b.py"]
        _zip(out / f"mediasift-{version}-py3-none-any.whl", files)

    monkeypatch.setattr(wheel, "_build", make)
    monkeypatch.setattr(wheel.release_check, "check_release", lambda files: [])
    if sdist_lacks_a_file:
        with pytest.raises(SystemExit, match=r"differs in mediasift/b\.py"):
            wheel.build(tmp_path)
    else:
        assert [file.name for file in wheel.build(tmp_path)] == [
            f"mediasift-{version}-py3-none-any.whl",
            f"mediasift-{version}.tar.gz",
        ]
    assert built == [("--sdist", False), ("--wheel", False), ("--wheel", True)]


def test_what_the_release_check_finds_stops_the_build(tmp_path, monkeypatch) -> None:
    version = wheel.release_check.source_version(wheel.ROOT)

    def make(kind: str, source: Path, out: Path) -> None:
        if kind == "--sdist":
            with tarfile.open(out / f"mediasift-{version}.tar.gz", "w:gz") as archive:
                archive.add(__file__, f"mediasift-{version}/pyproject.toml")
        else:
            _zip(out / f"mediasift-{version}-py3-none-any.whl", {"mediasift/a.py": "a"})

    monkeypatch.setattr(wheel, "_build", make)
    with pytest.raises(SystemExit, match="is missing"):
        wheel.build(tmp_path)


@pytest.mark.parametrize(
    "part",
    [{"state": "ready", "advice": ""}, {"state": "missing", "advice": "get it somewhere"}],
)
def test_an_installation_without_extras_has_to_say_what_to_do(part) -> None:
    good = {"state": "missing", "advice": "pip install something"}
    parts = {"heic": good, "raw": good, "window": good}
    wheel._expect_missing_parts({"installed": "package", "parts": parts})
    with pytest.raises(wheel.smoke.Failed):
        wheel._expect_missing_parts({"installed": "package", "parts": parts | {"raw": part}})
