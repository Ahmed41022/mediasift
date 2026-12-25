"""Look at the files of a release before anybody gets them.

    python packaging/release_check.py [--tag v1.2.3] [--inside BUNDLE]... <files...>

``files`` are what people will download: the installer, the AppImage, the wheel and the sdist.
``--inside`` names a package (a folder, or a .zip or .tar.* of one) that is looked into but not
published itself: an installer cannot be opened here, so what goes into it is checked instead.

Checked are the version (the same everywhere, and in the changelog when there is a tag), what the
files must hold and what they must never hold (tests, databases, media, keys, names of the person
or machine that built them), and their size. Everything wrong is reported at once, exit code 1.
When all is well, ``SHA256SUMS`` is written beside the files. Without any files only the version is
checked: that takes a second, and can be done before building.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import io
import re
import socket
import sys
import tarfile
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from pyi_archive import ArchiveError, has_archive, read_archive  # noqa: E402

SUMS = "SHA256SUMS"
MB = 1_000_000

# What a release consists of: how each file is named, and its size in MB, at least and at most.
# The limits are about one and a half times what the files had when this was written, so a file
# with everything in it twice, or with half of it missing, is noticed.
_ANY_VERSION = r"(?P<version>\d[0-9A-Za-z.+]*?)"
KINDS = {
    "installer": (rf"MediaSift-{_ANY_VERSION}-windows-x64-setup\.exe", 15, 90),
    "appimage": (rf"MediaSift-{_ANY_VERSION}-x86_64\.AppImage", 25, 130),
    "wheel": (rf"mediasift-{_ANY_VERSION}-py3-none-any\.whl", 0.3, 2),
    "sdist": (rf"mediasift-{_ANY_VERSION}\.tar\.gz", 0.3, 5),
    # The start program of the AppImage has libfuse in it, under the LGPL 2.1 and changed: that
    # licence asks for the source in the same place. release.yml packs it.
    "source of the AppImage's start program": (r"appimage-runtime-source\.tar\.gz", 1, 15),
}
RUNTIME_SOURCE = ("patches/libfuse/*.diff", "fuse-*.tar.*", "LICENSE")
STARTS = {"installer": (0, b"MZ"), "appimage": (8, b"AI\x02")}
BUNDLE_SIZE = (60, 260)  # MB, unpacked

RELEASE_VERSION = re.compile(r"\d+\.\d+\.\d+((a|b|rc)\d+)?")

DATABASES = ("*.sqlite", "*.sqlite3", "*.sqlite3-*", "*.db", "*.db-*")
MEDIA = tuple(
    f"*.{kind}"
    for kind in (
        *("jpg", "jpeg", "png", "webp", "gif", "bmp", "tif", "tiff", "heic", "heif", "avif"),
        *("dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf"),
        *("mp4", "mov", "mkv", "avi", "webm", "m4v", "3gp"),
        *("mp3", "m4a", "m4b", "flac", "wav", "ogg", "opus", "aac", "wma"),
    )
)
AGENT_FILES = (
    *("claude.md", "agents.md", "gemini.md", "copilot-instructions.md", ".mcp.json"),
    *(".claude", ".cursor", ".cursorrules", ".aider*", ".windsurf*", ".codex"),
)
KEY_FILES = (
    *("*.pem", "*.key", "*.pfx", "*.p12", "id_rsa*", "id_ed25519*", "id_ecdsa*"),
    *(".env", ".netrc", ".pypirc", ".git-credentials", "credentials*.json"),
)
COMPILED = ("*.pyc", "*.pyo", "__pycache__")
LOCAL = ("direct_url.json", ".git", ".ds_store", "thumbs.db", ".venv*", "*.log")

# A key is its first line and what follows. Libraries for keys have the first line alone.
KEYS = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s+[A-Za-z0-9+/=:, -]{20,}"
    rb"|\bgh[pousr]_[A-Za-z0-9]{36}|\bgithub_pat_[A-Za-z0-9_]{40,}"
    rb"|\bpypi-AgEI[A-Za-z0-9_-]{20,}|\bAKIA[0-9A-Z]{16}\b"
)
EMAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
MADE_UP_EMAIL = re.compile(rb"@(?:[A-Za-z0-9-]+\.)*(?:example\.(?:com|org|net)|invalid|test)$")
TEXTS = (".py", ".md", ".txt", ".toml", ".json", ".sql", ".js", ".css", ".html", ".svg", ".yml")
# Licences and notices name their authors, with addresses.
NOTICES = ("licenses/*", "*/licenses/*", "*/packaging/licenses/*", "third-party-notices.txt")

# A person's folder in our own code. Names that only stand in examples are allowed.
PERSON = re.compile(
    rb"(?:[A-Za-z]:[\\/]{1,4}Users|/home|/Users)[\\/]{1,4}(?P<name>[^\\/\s\"'`<>|:*?\0]{2,40})"
)
EXAMPLE_NAMES = frozenset({b"sara", b"user", b"you", b"me", b"public", b"name"})
BUILD_FOLDER = re.compile(
    # In pieces: this file is in the sdist, where the check would find itself.
    rb"[A-Za-z]:[\\/]{1,4}a[\\/]{1,4}mediasift[\\/]|/home/" rb"runner/work/mediasift/",
    re.IGNORECASE,
)
COMMON_USERS = frozenset({"root", "user", "admin", "runner", "runneradmin", "administrator"})


@dataclass(frozen=True)
class Member:
    """One file inside a wheel, an sdist or a package."""

    name: str
    read: Callable[[], bytes]


@dataclass
class Report:
    """Everything that is wrong."""

    problems: list[str] = field(default_factory=list)

    def add(self, where: str, what: str) -> None:
        self.problems.append(f"{where}: {what}")


# --- the version --------------------------------------------------------------------------------


def source_version(root: Path) -> str:
    """The version in the checkout."""
    text = (root / "src" / "mediasift" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "([^"]+)"', text)
    return found[1] if found else ""


def changelog_section(text: str, version: str) -> tuple[str, str]:
    """The date and the text of the section for ``version``; empty when there is none."""
    heads = list(re.finditer(r"^## (.+)$", text, re.MULTILINE))
    for number, head in enumerate(heads):
        name, _, date = head[1].partition(" - ")
        if name.strip("[] ") == version:
            end = heads[number + 1].start() if number + 1 < len(heads) else len(text)
            return date.strip(), text[head.end() : end].strip()
    return "", ""


def one_line_each(text: str) -> str:
    """Paragraphs and points on one line each: GitHub breaks the text of a release at line ends."""
    return re.sub(r"(?<=\S)\n[ ]*(?=[^\s#-])", " ", text)


def check_version(root: Path, version: str, tag: str | None, report: Report) -> None:
    """The tag, the source and the changelog say the same."""
    if not version:
        report.add("src/mediasift/__init__.py", "has no version")
    if tag is None:
        return
    if tag != f"v{version}":
        report.add("tag", f"is {tag}, but the version in the source is {version}")
    if not RELEASE_VERSION.fullmatch(version):
        report.add("version", f"{version} is not one to release (1.2.3, or 1.2.3rc1 before it)")
    changelog = root / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8") if changelog.is_file() else ""
    date, section = changelog_section(text, version)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        report.add("CHANGELOG.md", f'has no section "## {version} - YYYY-MM-DD"')
    elif not section:
        report.add("CHANGELOG.md", f"the section for {version} is empty")


# --- the files as a whole -----------------------------------------------------------------------


def kind_of(name: str) -> tuple[str, str]:
    """What a file of a release is, and the version in its name; empty when it has none."""
    for kind, (pattern, _, _) in KINDS.items():
        if found := re.fullmatch(pattern, name):
            return kind, found.groupdict().get("version", "")
    return "", ""


def check_files(files: list[Path], version: str, tag: str | None, report: Report) -> None:
    """Names, sizes and first bytes. A release has one of each kind."""
    seen: dict[str, str] = {}
    for file in files:
        if not file.is_file():
            report.add(str(file), "there is no such file")
            continue
        kind, named = kind_of(file.name)
        if not kind:
            report.add(file.name, "is not the name of a file of a release")
            continue
        if named and named != version:
            report.add(file.name, f"has version {named} in its name, not {version}")
        if kind in seen:
            report.add(file.name, f"is a second {kind}, beside {seen[kind]}")
        seen[kind] = file.name
        _, least, most = KINDS[kind]
        _check_size(file.name, file.stat().st_size, least, most, report)
        _check_start(file, kind, report)
    if tag is not None:
        for kind in KINDS:
            if kind not in seen:
                report.add("release", f"the {kind} is missing")


def _check_size(name: str, size: int, least: float, most: float, report: Report) -> None:
    if not least * MB <= size <= most * MB:
        report.add(name, f"has {size / MB:.1f} MB; between {least} and {most} were expected")


def _check_start(file: Path, kind: str, report: Report) -> None:
    if kind in STARTS:
        at, expected = STARTS[kind]
        with file.open("rb") as opened:
            start = opened.read(at + len(expected))
        if start[at:] != expected:
            report.add(file.name, f"does not begin like an {kind}")


# --- what is inside -----------------------------------------------------------------------------


def members(path: Path) -> Iterator[Member]:
    """The files in a folder, or in a .zip, .whl or .tar.*; reads each only when asked."""
    if path.is_dir():
        for file in sorted(path.rglob("*")):
            if file.is_file() and not file.is_symlink():
                yield Member(file.relative_to(path).as_posix(), file.read_bytes)
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as opened:
            for name in opened.namelist():
                if not name.endswith("/"):
                    yield Member(name, partial(opened.read, name))
    else:
        with tarfile.open(path) as tar:
            for info in tar:
                data = tar.extractfile(info) if info.isfile() else None
                if data is not None:
                    yield Member(info.name.removeprefix("./"), data.read)


def package_files(root: Path) -> dict[str, bytes]:
    """The files of the Python package in the checkout, by their name in a wheel."""
    source = root / "src"
    return {
        file.relative_to(source).as_posix(): _plain(file.read_bytes())
        for file in sorted((source / "mediasift").rglob("*"))
        if file.is_file() and not _named(file.relative_to(source).as_posix(), COMPILED)
    }


def _plain(data: bytes) -> bytes:
    """The same on every system: a checkout on Windows may have other line ends."""
    return data.replace(b"\r\n", b"\n")


def _named(name: str, patterns: Iterable[str]) -> bool:
    """Whether the file, or a folder it is in, has one of these names."""
    parts = PurePosixPath(name.lower()).parts
    return any(fnmatchcase(part, pattern) for part in parts for pattern in patterns)


def check_wheel(file: Path, root: Path, version: str, report: Report) -> None:
    """The wheel is the Python package of this checkout and its description, nothing else."""
    info = f"mediasift-{version}.dist-info/"
    found = {}
    for member in members(file):
        data = member.read()
        found[member.name] = data
        if not member.name.startswith(("mediasift/", info)):
            report.add(file.name, f"{member.name} does not belong in a wheel")
        check_member(file.name, member.name, data, report, own=True)
    _compare(file.name, "", found, root, report)
    _need(file.name, found, [f"{info}METADATA", f"{info}licenses/LICENSE"], report)
    _check_metadata(file.name, found.get(f"{info}METADATA", b""), version, report)


def check_sdist(file: Path, root: Path, version: str, report: Report) -> None:
    """The sdist is the source, in one folder, enough to build the wheel from."""
    top = f"mediasift-{version}/"
    found = {}
    for member in members(file):
        data = member.read()
        found[member.name] = data
        if not member.name.startswith(top):
            report.add(file.name, f"{member.name} is outside the folder {top}")
        check_member(file.name, member.name, data, report, own=False)
    _compare(file.name, f"{top}src/", found, root, report)
    needed = ["PKG-INFO", "pyproject.toml", "README.md", "LICENSE"]
    _need(file.name, found, [top + name for name in needed], report)
    _check_metadata(file.name, found.get(f"{top}PKG-INFO", b""), version, report)


def check_runtime_source(file: Path, _root: Path, _version: str, report: Report) -> None:
    """Its own source with the changes it makes to libfuse, and libfuse as it was before them."""
    names = [member.name for member in members(file)]
    for pattern in RUNTIME_SOURCE:
        if not any(fnmatchcase(name, f"*/{pattern}") for name in names):
            report.add(file.name, f"has no {pattern}")


def _compare(where: str, prefix: str, found: dict[str, bytes], root: Path, report: Report) -> None:
    """Every file of the package is there and has the content it has in the checkout."""
    expected = package_files(root)
    ours = {
        name.removeprefix(prefix): data
        for name, data in found.items()
        if name.startswith(f"{prefix}mediasift/")
    }
    for name, data in expected.items():
        if name not in ours:
            report.add(where, f"{name} is missing")
        elif _plain(ours[name]) != data:
            report.add(where, f"{name} is not the same as in the source")
    for name in ours:
        if name not in expected and not _named(name, COMPILED):
            report.add(where, f"{name} is not in the source")


def _need(where: str, found: Iterable[str], names: Iterable[str], report: Report) -> None:
    there = set(found)
    for name in names:
        if name not in there:
            report.add(where, f"{name} is missing")


def _check_metadata(where: str, metadata: bytes, version: str, report: Report) -> None:
    named = re.search(rb"^Version: (.+?)\r?$", metadata, re.MULTILINE)
    if metadata and (named is None or named[1].decode("utf-8", "replace") != version):
        report.add(where, f"its description does not say version {version}")


# --- the package that goes into the installer and the AppImage ----------------------------------


def check_bundle(path: Path, root: Path, version: str, report: Report) -> None:
    """Look into a package, also into the Python code packed into its programs."""
    if not path.exists():
        report.add(str(path), "there is no such file or folder")
        return
    found: dict[str, bytes | None] = {}
    size = programs = 0
    for member in members(_unwrapped(path)):
        data = member.read()
        name = _inside(member.name)
        size += len(data)
        keep = name.startswith("_internal/mediasift/") or name == "THIRD-PARTY-NOTICES.txt"
        found[name] = data if keep else None
        check_member(path.name, name, data, report, own=name.startswith("_internal/mediasift/"))
        if "/" not in name and has_archive(data):
            programs += 1
            _check_archive(f"{path.name}: {name}", data, report)
    if programs != 2:
        report.add(path.name, f"has {programs} programs, not 2")
    _check_size(path.name, size, *BUNDLE_SIZE, report)
    _check_bundle_files(path.name, found, root, version, report)


def _unwrapped(path: Path) -> Path:
    """The archive in a folder that has nothing else: artifacts are downloaded like that."""
    if path.is_dir():
        first = list(path.iterdir())[:2]
        if len(first) == 1 and first[0].is_file():
            return first[0]
    return path


def _inside(name: str) -> str:
    """A name below the folder of the programs: archives may have that folder in front."""
    parts = name.split("/")
    return "/".join(parts[1:]) if len(parts) > 1 and parts[0] == "MediaSift" else name


def _check_bundle_files(
    where: str, found: dict[str, bytes | None], root: Path, version: str, report: Report
) -> None:
    for name, data in package_files(root).items():
        # The code is in the programs; the marker for type checkers is of no use there.
        if name.endswith((".py", "py.typed")):
            continue
        there = found.get(f"_internal/{name}")
        if there is None:
            report.add(where, f"_internal/{name} is missing")
        elif _plain(there) != data:
            report.add(where, f"_internal/{name} is not the same as in the source")
    _need(where, found, ["LICENSE.txt", "THIRD-PARTY-NOTICES.txt"], report)
    if not any(name.startswith("licenses/") for name in found):
        report.add(where, "the folder licenses is missing")
    notice = found.get("THIRD-PARTY-NOTICES.txt")
    if notice is not None and not notice.startswith(f"MediaSift {version}:".encode()):
        report.add(where, f"THIRD-PARTY-NOTICES.txt is not that of version {version}")


def _check_archive(where: str, program: bytes, report: Report) -> None:
    try:
        entries = list(read_archive(program))
    except ArchiveError as error:
        report.add(where, str(error))
        return
    if not any(entry.name.startswith("mediasift") for entry in entries):
        report.add(where, "has no code of MediaSift in it")
    for entry in entries:
        own = entry.name.split(".")[0] == "mediasift" or (
            entry.is_script and not entry.name.startswith("pyi")
        )
        _check_private(where, entry.name, entry.data, report, own=own)


# --- what must never be in any of them ----------------------------------------------------------


def check_member(where: str, name: str, data: bytes, report: Report, *, own: bool) -> None:
    """Look at one file: its name, and what is in it. ``own`` is code we wrote and publish."""
    for what, patterns in (
        ("a database", DATABASES),
        ("a file of a tool that writes code", AGENT_FILES),
        ("a key or a password file", KEY_FILES),
        ("compiled Python", COMPILED),
        ("a file of the machine that built this", LOCAL),
    ):
        if _named(name, patterns):
            report.add(where, f"{name}: {what}")
    if _named(name, MEDIA) and "docs/images/" not in name:
        report.add(where, f"{name}: a picture, video or sound")
    if own and _named(name, ("tests", "test_*.py", "conftest.py")):
        report.add(where, f"{name}: a test")
    _check_private(where, name, data, report, own=own)
    if name.lower().endswith(TEXTS) and not _is_notice(name) and not _from_others(name):
        for address in sorted({found for found in EMAIL.findall(data) if _is_real(found)}):
            report.add(where, f"{name}: the e-mail address {address.decode()}")


def _is_notice(name: str) -> bool:
    return any(fnmatchcase(name.lower(), pattern) for pattern in NOTICES)


def _from_others(name: str) -> bool:
    """In a package: files that came with a library."""
    return name.startswith("_internal/") and not name.startswith("_internal/mediasift/")


def _is_real(address: bytes) -> bool:
    return MADE_UP_EMAIL.search(address) is None


def _check_private(where: str, name: str, data: bytes, report: Report, *, own: bool) -> None:
    if KEYS.search(data):
        report.add(where, f"{name}: a private key or an access token")
    for private in this_machine():
        if private.search(data):
            report.add(where, f"{name}: names the machine or the person that built it")
            break
    if found := BUILD_FOLDER.search(data):
        report.add(where, f"{name}: the build folder {_shown(found[0])}")
    if own:
        for person in PERSON.finditer(data):
            if person["name"].lower() not in EXAMPLE_NAMES:
                report.add(where, f"{name}: somebody's folder {_shown(person[0])}")


def _shown(data: bytes) -> str:
    return data.decode("utf-8", "replace")


_machine: list[re.Pattern[bytes]] = []


def this_machine() -> list[re.Pattern[bytes]]:
    """What would give away the machine this runs on, and its user."""
    if not _machine:
        _machine.extend(private_patterns(Path.home(), ROOT, _user(), socket.gethostname()))
    return _machine


def _user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):  # no name for this user
        return ""


def private_patterns(home: Path, root: Path, user: str, host: str) -> list[re.Pattern[bytes]]:
    """Patterns for these folders and names, however the slashes are written."""
    patterns = []
    # The home of a build machine names nobody, and GitHub's own Python was built in one like it.
    folders = (root,) if user.lower() in COMMON_USERS else (home, root)
    for folder in folders:
        if len(folder.parts) > 2:  # "/root" is on every system
            parts = [re.escape(part.strip("\\/").encode()) for part in folder.parts]
            patterns.append(re.compile(rb"[\\/]{1,4}".join(filter(None, parts)), re.IGNORECASE))
    if len(user) > 3 and user.lower() not in COMMON_USERS:
        patterns.append(re.compile(rb"[\\/]" + re.escape(user.encode()) + rb"[\\/]"))
    if len(host) > 5 and host.lower() not in {"localhost", "ubuntu"}:
        patterns.append(re.compile(rb"\b" + re.escape(host.encode()) + rb"\b"))
    return patterns


# --- all together -------------------------------------------------------------------------------


def check_release(
    files: list[Path], *, inside: Iterable[Path] = (), tag: str | None = None, root: Path = ROOT
) -> list[str]:
    """Every problem of these files; an empty list when they can be published."""
    report = Report()
    version = source_version(root)
    check_version(root, version, tag, report)
    check_files(files, version, tag, report)
    looks = {
        "wheel": check_wheel,
        "sdist": check_sdist,
        "source of the AppImage's start program": check_runtime_source,
    }
    for file in files:
        look = looks.get(kind_of(file.name)[0])
        if look is not None and file.is_file():
            _opened(look, file, root, version, report)
    for bundle in inside:
        _opened(check_bundle, bundle, root, version, report)
    return report.problems


def check_version_only(tag: str | None, root: Path = ROOT) -> list[str]:
    """What can be said before anything is built."""
    report = Report()
    check_version(root, source_version(root), tag, report)
    return report.problems


def _opened(
    look: Callable[[Path, Path, str, Report], None],
    file: Path,
    root: Path,
    version: str,
    report: Report,
) -> None:
    try:
        look(file, root, version, report)
    except (OSError, EOFError, zipfile.BadZipFile, tarfile.TarError) as error:
        report.add(file.name, f"cannot be opened: {error}")


def sums(files: Iterable[Path]) -> str:
    """The lines of ``SHA256SUMS``, as ``sha256sum --check`` reads them."""
    text = io.StringIO()
    for file in sorted(files, key=lambda file: file.name):
        with file.open("rb") as opened:
            digest = hashlib.file_digest(opened, "sha256").hexdigest()
        text.write(f"{digest}  {file.name}\n")
    return text.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the files of a release.")
    parser.add_argument("files", type=Path, nargs="*", help="what people will download")
    parser.add_argument("--tag", help="the tag of the release, such as v1.2.3")
    parser.add_argument(
        "--inside",
        type=Path,
        action="append",
        default=[],
        help="a package that is looked into but not published itself; can be repeated",
    )
    parser.add_argument("--notes", type=Path, help="write the text of the changelog here")
    args = parser.parse_args()
    if args.files or args.inside:
        problems = check_release(args.files, inside=args.inside, tag=args.tag)
    else:
        problems = check_version_only(args.tag)
    for problem in problems:
        print(f"release: {problem}", file=sys.stderr)
    if problems:
        print(f"release: {len(problems)} problems, not to be published", file=sys.stderr)
        return 1
    if not args.files:
        print(f"release: version {source_version(ROOT)} is fine")
        return 0
    out = args.files[0].parent / SUMS
    out.write_text(sums(args.files), encoding="utf-8", newline="\n")
    if args.notes:
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        section = changelog_section(text, source_version(ROOT) if args.tag else "Unreleased")[1]
        args.notes.write_text(one_line_each(section) + "\n", encoding="utf-8", newline="\n")
    print(out.read_text(encoding="utf-8"), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
