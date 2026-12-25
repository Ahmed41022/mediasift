"""The check before a release: a good set of files passes, and each bad thing is named."""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from tests.packaging.made_up import DLL, ROOT, make_bundle, program

import release_check  # isort: skip

VERSION = "1.2.3"
INFO = f"mediasift-{VERSION}.dist-info/"
TOP = f"mediasift-{VERSION}/"
WHEEL = f"mediasift-{VERSION}-py3-none-any.whl"
SDIST = f"mediasift-{VERSION}.tar.gz"
SETUP = f"MediaSift-{VERSION}-windows-x64-setup.exe"
APPIMAGE = f"MediaSift-{VERSION}-x86_64.AppImage"
RUNTIME = "appimage-runtime-source.tar.gz"
# Written in pieces: this file is in the sdist, where the check would find them.
KEY = b"-----BEGIN PRIVATE " + b"KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n"
TOKEN = b'TOKEN = "gh' + b"p_" + b"a1B2" * 9 + b'"\n'
ADDRESS = b"jane.doe" + b"@mail-host.net"

CHANGELOG = """# Changelog

## Unreleased

Later.

## 1.2.3 - 2026-12-30

- Finds copies.

## 1.2.2 - 2026-12-01

- Older.
"""

SOURCE = {
    "mediasift/__init__.py": f'__version__ = "{VERSION}"\n'.encode(),
    "mediasift/api.py": b"def scan() -> None: ...\n",
    "mediasift/py.typed": b"",
    "mediasift/db/migrations/0001_initial.sql": b"CREATE TABLE files (id INTEGER);\n",
    "mediasift/web/static/icon.svg": b"<svg/>\n",
    "mediasift/web/static/index.html": b"<html></html>\n",
}


@pytest.fixture(autouse=True)
def small_files_are_fine(monkeypatch) -> None:
    kinds = {kind: (name, 0, most) for kind, (name, _, most) in release_check.KINDS.items()}
    monkeypatch.setattr(release_check, "KINDS", kinds)
    monkeypatch.setattr(release_check, "BUNDLE_SIZE", (0, 260))


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    for name, data in SOURCE.items():
        file = root / "src" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    (root / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    return root


def wheel_files() -> dict[str, bytes]:
    metadata = f"Metadata-Version: 2.4\nName: mediasift\nVersion: {VERSION}\n".encode()
    return {
        **SOURCE,
        f"{INFO}METADATA": metadata,
        f"{INFO}RECORD": b"",
        f"{INFO}licenses/LICENSE": b"MIT License\n",
    }


def sdist_files() -> dict[str, bytes]:
    source = {f"{TOP}src/{name}": data for name, data in SOURCE.items()}
    return {
        **source,
        f"{TOP}PKG-INFO": f"Name: mediasift\nVersion: {VERSION}\n".encode(),
        f"{TOP}pyproject.toml": b"[project]\n",
        f"{TOP}README.md": b"# MediaSift\n",
        f"{TOP}LICENSE": b"MIT License\n",
        f"{TOP}tests/test_api.py": b'HOME = "/home/ali/Pictures"\n',
    }


def make_wheel(folder: Path, files: dict[str, bytes], name: str = WHEEL) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / name, "w") as wheel:
        for member, data in files.items():
            wheel.writestr(member, data)
    return folder / name


def make_tar(file: Path, files: dict[str, bytes]) -> Path:
    file.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(file, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return file


def make_release(folder: Path) -> list[Path]:
    """The five files people download."""
    files = [make_wheel(folder, wheel_files()), make_tar(folder / SDIST, sdist_files())]
    (folder / SETUP).write_bytes(DLL)
    (folder / APPIMAGE).write_bytes(b"\x7fELF\2\1\1\0AI\2" + bytes(50))
    source = make_tar(folder / RUNTIME, runtime_files())
    return [*files, folder / SETUP, folder / APPIMAGE, source]


def runtime_files() -> dict[str, bytes]:
    names = ("LICENSE", "patches/libfuse/mount.c.diff", "fuse-3.15.0.tar.xz")
    return {f"appimage-runtime-source/{name}": b"text" for name in names}


def bundle_files() -> dict[str, bytes]:
    data = {name: text for name, text in SOURCE.items() if not name.endswith((".py", ".typed"))}
    return {**data, "PySide6/Qt6Core.dll": DLL}


def finished_bundle(folder: Path, files: dict[str, bytes]) -> Path:
    bundle = make_bundle(folder, files)
    (bundle / "LICENSE.txt").write_text("MIT License\n")
    (bundle / "licenses").mkdir()
    (bundle / "licenses" / "qt.txt").write_text(f"Written by {ADDRESS.decode()}\n")
    notice = f"MediaSift {VERSION}: licences of what is in this package\n"
    (bundle / "THIRD-PARTY-NOTICES.txt").write_text(notice)
    return bundle


def test_a_good_release(tmp_path, checkout) -> None:
    files = make_release(tmp_path / "out")
    bundle = finished_bundle(tmp_path / "bundle", bundle_files())
    found = release_check.check_release(files, inside=[bundle], tag="v1.2.3", root=checkout)
    assert found == []


# --- the wheel


def _wheel_problems(tmp_path: Path, checkout: Path, files: dict[str, bytes]) -> list[str]:
    wheel = make_wheel(tmp_path / "out", files)
    return release_check.check_release([wheel], root=checkout)


@pytest.mark.parametrize(
    ("name", "data", "said"),
    [
        ("tests/test_api.py", b"", "does not belong in a wheel"),
        ("mediasift/tests/test_api.py", b"", "a test"),
        ("mediasift/__pycache__/api.cpython-313.pyc", b"", "compiled Python"),
        ("mediasift/library.sqlite3", b"", "a database"),
        ("mediasift/cat.jpg", b"", "a picture, video or sound"),
        ("mediasift/CLAUDE.md", b"", "a file of a tool that writes code"),
        ("mediasift/.claude/settings.json", b"", "a file of a tool that writes code"),
        ("mediasift/server.pem", b"", "a key or a password file"),
        ("mediasift/.env", b"", "a key or a password file"),
        (f"{INFO}direct_url.json", b"", "a file of the machine that built this"),
        ("mediasift/extra.py", b"", "is not in the source"),
        ("mediasift/web/secret.txt", KEY, "a private key or an access token"),
        ("mediasift/web/token.txt", TOKEN, "a private key or an access token"),
        ("mediasift/web/who.txt", b"by " + ADDRESS, "the e-mail address jane.doe@"),
        ("mediasift/web/w.txt", rb"C:\Users\Jane\src", r"somebody's folder C:\Users\Jane"),
        ("mediasift/web/w.txt", rb"'C:\\Users\\Jane\\src'", "somebody's folder"),
        ("mediasift/web/w.txt", b"/home/jane/src", "somebody's folder /home/jane"),
        ("mediasift/web/w.txt", b"D:\\a\\media" + b"sift\\mediasift\\src", "the build folder"),
    ],
)
def test_a_wheel_with_something_that_must_not_be_there(
    tmp_path, checkout, name: str, data: bytes, said: str
) -> None:
    problems = _wheel_problems(tmp_path, checkout, {**wheel_files(), name: data})
    assert any(name in problem and said in problem for problem in problems), problems


def test_a_good_wheel_has_no_problem(tmp_path, checkout) -> None:
    files = {
        **wheel_files(),
        "mediasift/api.py": SOURCE["mediasift/api.py"].replace(b"\n", b"\r\n"),
    }
    assert _wheel_problems(tmp_path, checkout, files) == []


@pytest.mark.parametrize(
    "name",
    [
        "mediasift/py.typed",
        "mediasift/db/migrations/0001_initial.sql",
        "mediasift/web/static/icon.svg",
        f"{INFO}licenses/LICENSE",
        f"{INFO}METADATA",
    ],
)
def test_a_wheel_without_something_it_needs(tmp_path, checkout, name: str) -> None:
    files = wheel_files()
    del files[name]
    assert _wheel_problems(tmp_path, checkout, files) == [f"{WHEEL}: {name} is missing"]


def test_a_wheel_of_an_older_source(tmp_path, checkout) -> None:
    files = {**wheel_files(), "mediasift/api.py": b"old\n"}
    problems = _wheel_problems(tmp_path, checkout, files)
    assert problems == [f"{WHEEL}: mediasift/api.py is not the same as in the source"]


def test_the_description_says_another_version(tmp_path, checkout) -> None:
    files = {**wheel_files(), f"{INFO}METADATA": b"Name: mediasift\nVersion: 1.2.4\n"}
    problems = _wheel_problems(tmp_path, checkout, files)
    assert problems == [f"{WHEEL}: its description does not say version 1.2.3"]


def test_the_machine_that_built_it(tmp_path, checkout, monkeypatch) -> None:
    patterns = release_check.private_patterns(
        Path("/home/jane"), Path("/srv/work/checkout"), "jane", "janes-laptop"
    )
    monkeypatch.setattr(release_check, "_machine", patterns)
    for data in (b"/srv/work/checkout/src", rb"\\srv\\work\\checkout", b"on janes-laptop at"):
        files = {**sdist_files(), f"{TOP}docs/note.txt": data}
        sdist = make_tar(tmp_path / "out" / SDIST, files)
        problems = release_check.check_release([sdist], root=checkout)
        said = f"{SDIST}: {TOP}docs/note.txt: names the machine or the person that built it"
        assert problems == [said]


def test_names_that_are_on_every_machine_are_no_trace() -> None:
    assert release_check.private_patterns(Path("/root"), Path("/x"), "root", "ubuntu") == []


# --- the sdist


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("elsewhere.txt", "is outside the folder"),
        (f"{TOP}AGENTS.md", "a file of a tool that writes code"),
        (f"{TOP}docs/holiday.png", "a picture, video or sound"),
        (f"{TOP}.git/config", "a file of the machine that built this"),
        (f"{TOP}library.sqlite3-wal", "a database"),
    ],
)
def test_an_sdist_with_something_that_must_not_be_there(
    tmp_path, checkout, name: str, said: str
) -> None:
    sdist = make_tar(tmp_path / SDIST, {**sdist_files(), name: b""})
    problems = release_check.check_release([sdist], root=checkout)
    assert len(problems) == 1
    assert name in problems[0]
    assert said in problems[0]


def test_the_screenshots_of_the_documentation_may_be_there(tmp_path, checkout) -> None:
    sdist = make_tar(tmp_path / SDIST, {**sdist_files(), f"{TOP}docs/images/window.png": b""})
    assert release_check.check_release([sdist], root=checkout) == []


def test_an_sdist_without_a_migration(tmp_path, checkout) -> None:
    files = sdist_files()
    del files[f"{TOP}src/mediasift/db/migrations/0001_initial.sql"]
    problems = release_check.check_release([make_tar(tmp_path / SDIST, files)], root=checkout)
    assert problems == [f"{SDIST}: mediasift/db/migrations/0001_initial.sql is missing"]


# --- the package


def _bundle_problems(checkout: Path, bundle: Path) -> list[str]:
    return release_check.check_release([], inside=[bundle], root=checkout)


@pytest.mark.parametrize(
    ("name", "data", "said"),
    [
        ("_internal/mediasift/web/static/index.html", None, "is missing"),
        ("_internal/mediasift/web/static/index.html", b"old", "is not the same as in the source"),
        ("_internal/x-1.dist-info/direct_url.json", b"{}", "a file of the machine"),
        ("THIRD-PARTY-NOTICES.txt", None, "THIRD-PARTY-NOTICES.txt is missing"),
        ("THIRD-PARTY-NOTICES.txt", b"MediaSift 1.0: licences", "is not that of version 1.2.3"),
        ("licenses/qt.txt", None, "the folder licenses is missing"),
        ("mediasift.exe", None, "has 1 programs, not 2"),
        ("mediasift.exe", DLL, "has 1 programs, not 2"),
    ],
)
def test_a_package_with_a_fault(
    tmp_path, checkout, name: str, data: bytes | None, said: str
) -> None:
    bundle = finished_bundle(tmp_path / "MediaSift", bundle_files())
    if data is None:
        (bundle / name).unlink()
    else:
        (bundle / name).parent.mkdir(parents=True, exist_ok=True)
        (bundle / name).write_bytes(data)
    problems = _bundle_problems(checkout, bundle)
    assert len(problems) == 1, problems
    assert said in problems[0]


def test_paths_inside_the_programs(tmp_path, checkout, monkeypatch) -> None:
    """The modules are compressed: looking at the file from outside would find nothing."""
    monkeypatch.setattr(release_check, "_machine", [re.compile(rb"/home/jane")])
    bundle = finished_bundle(tmp_path / "MediaSift", bundle_files())
    modules = {
        "mediasift.api": rb"C:\Users\Jane\mediasift\api.py",
        "numpy.config": rb"C:\Users\somebody-at-numpy\build",
        "rich.table": b"/home/jane/lib/rich",
    }
    (bundle / "mediasift.exe").write_bytes(program(modules, {"cli": b""}))
    where = "MediaSift: mediasift.exe"
    assert _bundle_problems(checkout, bundle) == [
        rf"{where}: mediasift.api: somebody's folder C:\Users\Jane",
        f"{where}: rich.table: names the machine or the person that built it",
    ]


def test_a_package_as_it_comes_from_an_artifact(tmp_path, checkout) -> None:
    """A folder with one archive in it, which has the folder MediaSift inside."""
    bundle = finished_bundle(tmp_path / "MediaSift", bundle_files())
    (tmp_path / "artifact").mkdir()
    with tarfile.open(tmp_path / "artifact" / "bundle.tar.gz", "w:gz") as tar:
        tar.add(bundle, "MediaSift")
    assert _bundle_problems(checkout, tmp_path / "artifact") == []


def test_a_package_that_is_not_there(tmp_path, checkout) -> None:
    problems = _bundle_problems(checkout, tmp_path / "bundle-linux")
    assert len(problems) == 1
    assert "no such file or folder" in problems[0]


# --- the files as a whole, and the version


def test_everything_wrong_is_said_at_once(tmp_path, checkout) -> None:
    files = make_release(tmp_path / "out")
    make_wheel(tmp_path / "out", {**wheel_files(), "x.jpg": b"", "mediasift/y.db": b""})
    files[2].write_bytes(b"not a program")
    problems = release_check.check_release(files[:3], tag="v1.2.4", root=checkout)
    for said in ("x.jpg", "y.db", "does not begin like an installer", "the appimage is missing"):
        assert any(said in problem for problem in problems), said
    assert "tag: is v1.2.4, but the version in the source is 1.2.3" in problems


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("mediasift-1.2.2-py3-none-any.whl", "has version 1.2.2 in its name, not 1.2.3"),
        ("notes.txt", "is not the name of a file of a release"),
    ],
)
def test_names_of_files(tmp_path, checkout, name: str, said: str) -> None:
    files = {k.replace("1.2.3", "1.2.2"): v for k, v in wheel_files().items()}
    file = make_wheel(tmp_path, files, name)
    problems = release_check.check_release([file], root=checkout)
    assert any(problem == f"{name}: {said}" for problem in problems), problems


def test_a_file_that_is_too_large(tmp_path, checkout, monkeypatch) -> None:
    pattern = release_check.KINDS["wheel"][0]
    monkeypatch.setitem(release_check.KINDS, "wheel", (pattern, 0, 0.001))
    problems = _wheel_problems(tmp_path, checkout, wheel_files())
    assert len(problems) == 1
    assert "between 0 and 0.001 were expected" in problems[0]


def test_a_damaged_wheel(tmp_path, checkout) -> None:
    (tmp_path / WHEEL).write_bytes(b"PK, but no more")
    problems = release_check.check_release([tmp_path / WHEEL], root=checkout)
    assert len(problems) == 1
    assert "cannot be opened" in problems[0]


@pytest.mark.parametrize("version", ["1.2.3.dev0", "1.2", "1.2.3+local"])
def test_versions_that_are_not_released(checkout, version: str) -> None:
    source = checkout / "src" / "mediasift" / "__init__.py"
    source.write_text(f'__version__ = "{version}"\n')
    problems = release_check.check_version_only(f"v{version}", checkout)
    assert any("is not one to release" in problem for problem in problems)
    assert release_check.check_version_only(None, checkout) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("## 1.2.3 - 2026-12-30", "## 1.2.3"),
        ("## 1.2.3 - 2026-12-30", "## 1.2.3 - soon"),
        ("## 1.2.3 - 2026-12-30", "## 1.2.30 - 2026-12-30"),
        ("- Finds copies.\n", ""),
    ],
)
def test_the_changelog_has_a_dated_section(checkout, old: str, new: str) -> None:
    assert release_check.check_version_only("v1.2.3", checkout) == []
    (checkout / "CHANGELOG.md").write_text(CHANGELOG.replace(old, new), encoding="utf-8")
    problems = release_check.check_version_only("v1.2.3", checkout)
    assert len(problems) == 1
    assert problems[0].startswith("CHANGELOG.md: ")


def test_the_notes_are_only_those_of_this_version() -> None:
    assert release_check.changelog_section(CHANGELOG, "1.2.3") == ("2026-12-30", "- Finds copies.")
    assert release_check.changelog_section(CHANGELOG, "9") == ("", "")


def test_the_notes_have_one_line_for_each_paragraph_and_point() -> None:
    text = "First\nversion.\n\n- **One**\n  two - three.\n- Four.\n\n## More\n\n[a\nb](c)"
    assert release_check.one_line_each(text) == (
        "First version.\n\n- **One** two - three.\n- Four.\n\n## More\n\n[a b](c)"
    )


def test_the_sums(tmp_path) -> None:
    for name in ("b.whl", "a.exe"):
        (tmp_path / name).write_bytes(name.encode())
    text = release_check.sums([tmp_path / "b.whl", tmp_path / "a.exe"])
    first, second = text.splitlines()
    assert first == f"{hashlib.sha256(b'a.exe').hexdigest()}  a.exe"
    assert second.endswith("  b.whl")


def test_the_real_checkout_and_the_command(tmp_path) -> None:
    """Run as CI runs it: on a file that is no release, with nothing written."""
    script = ROOT / "packaging" / "release_check.py"
    file = tmp_path / "strange.zip"
    file.write_bytes(b"")
    done = subprocess.run(
        [sys.executable, str(script), str(file)], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 1
    assert "strange.zip: is not the name of a file of a release" in done.stderr
    assert not (tmp_path / "SHA256SUMS").exists()
    fine = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert fine.returncode == 0, fine.stderr


def test_the_real_changelog_has_a_section_to_go_on_with() -> None:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## (Unreleased|\d+\.\d+\.\d+ - \d{4}-\d{2}-\d{2})$", text, re.MULTILINE)


@pytest.mark.parametrize("missing", ["patches/libfuse/mount.c.diff", "fuse-3.15.0.tar.xz"])
def test_the_source_of_libfuse_goes_with_the_appimage(checkout, tmp_path, missing) -> None:
    """The LGPL 2.1 asks for it: the original and our supplier's change to it."""
    files = runtime_files()
    del files[f"appimage-runtime-source/{missing}"]
    source = make_tar(tmp_path / "out" / RUNTIME, files)
    problems = release_check.check_release([source], root=checkout)
    assert len(problems) == 1 and RUNTIME in problems[0] and "has no" in problems[0]


def test_the_check_does_not_find_itself_on_the_machines_of_github() -> None:
    """Its own source is in the sdist, which is made there."""
    patterns = release_check.private_patterns(
        Path("/home") / "runner",
        Path("/home") / "runner/work/mediasift/mediasift",
        "runner",
        "runnervm",
    )
    source = (ROOT / "packaging" / "release_check.py").read_bytes()
    assert not [pattern.pattern for pattern in patterns if pattern.search(source)]
    assert not release_check.BUILD_FOLDER.search(source)


def test_the_home_of_a_build_machine_names_nobody_but_our_folder_there_does() -> None:
    home = Path("/home") / "runner"
    root = home / "work/mediasift/mediasift"
    found = release_check.private_patterns(home, root, "runner", "")
    hosted_python = b"/home/" + b"runner/work/python-versions/build/python"
    assert not any(pattern.search(hosted_python) for pattern in found)
    ours = b"/home/" + b"runner/work/mediasift/mediasift/src/mediasift/api.py"
    assert any(pattern.search(ours) for pattern in found)
    person = release_check.private_patterns(Path("/home") / "sara", root, "sara", "")
    assert any(pattern.search(b"/home/" + b"sara/python") for pattern in person)
