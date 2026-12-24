"""Check what is in a package of MediaSift, and write the licence notices into it.

    python packaging/notices.py <bundle folder> [--appimage]

Run it with the Python that built the package: versions and licence texts are taken from what is
installed there, after checking that the files in the package are the same ones. It

- stops with a message, and writes nothing, when a program file or a Python package belongs to no
  component in ``licenses/components.toml``, when a licence is not one we may ship, when a wheel is
  a version whose contents nobody has looked at, or when a licence text is missing;
- writes ``THIRD-PARTY-NOTICES.txt``, ``LICENSE.txt`` and the folder ``licenses`` into the package.

With ``--appimage`` the package already has its notices, and only the start program of an AppImage
is added to them. That needs none of the installed packages.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import platform
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tomllib
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Protocol

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from pyi_archive import ArchiveError, has_archive, read_archive  # noqa: E402

COMPONENTS = HERE / "licenses" / "components.toml"
KEPT_TEXTS = HERE / "licenses" / "texts"
NOTICE = "THIRD-PARTY-NOTICES.txt"
LICENCE = "LICENSE.txt"
TEXTS = "licenses"
INTERNAL = "_internal"
HOW_TO_ADD = "see docs/licences.md"

PROGRAM_NAMES = ("*.exe", "*.dll", "*.pyd", "*.so", "*.so.*")
PROGRAM_STARTS = (b"MZ", b"\x7fELF")
_LICENCE_FILE = re.compile(r"(LICEN[CS]E|COPYING|COPYRIGHT|NOTICE|AUTHORS)", re.IGNORECASE)
_COMMON = re.compile(r"/usr/share/common-licenses/([A-Za-z0-9]+(?:-[0-9]+(?:\.[0-9]+)*)?)")
_APPIMAGE_START = "\n\nTHE START PROGRAM OF THE APPIMAGE\n"
WIDTH = 100


class NoticeError(Exception):
    """A fact the notice needs could not be found out."""


# --- what components.toml says ---------------------------------------------------------------


@dataclass(frozen=True)
class Part:
    """A library of others that lies inside the files of a component, or beside them."""

    name: str
    licences: tuple[str, ...]
    copyright: str
    home: str
    version: str = ""
    offered: str = ""


@dataclass(frozen=True)
class Component:
    """Something with a licence of its own, and how to recognise it in a package."""

    name: str
    licences: tuple[str, ...]
    copyright: str
    home: str
    offered: str = ""
    version: str = ""
    source: str = ""
    files: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    reviewed: tuple[str, ...] = ()
    texts: tuple[str, ...] = ()
    beside: str = ""  # "with" in the file
    appimage: bool = False
    lgpl: bool = False
    replace: str = ""
    note: str = ""
    parts: tuple[Part, ...] = ()

    @property
    def is_from_system(self) -> bool:
        """Whether the build system's own package knows its version, source and licence text."""
        return self.version == "ubuntu"


@dataclass(frozen=True)
class Refused:
    """What must never be in a package."""

    why: str
    files: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()


@dataclass(frozen=True)
class Table:
    """The whole of ``components.toml`` for one system."""

    allowed: frozenset[str]
    refused: tuple[Refused, ...]
    components: tuple[Component, ...]


def read_table(path: Path, system: str) -> Table:
    """Read ``components.toml``, keeping what is said about ``system``."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return Table(
        frozenset(data["allowed"]),
        tuple(Refused(**_tuples(entry)) for entry in data.get("refused", ())),
        tuple(_component(entry, system) for entry in data.get("component", ())),
    )


def _component(entry: dict[str, Any], system: str) -> Component:
    values = _for_system(entry, system)
    values["beside"] = values.pop("with", "")
    parts = values.pop("parts", ())
    values["parts"] = tuple(
        Part(**_tuples({k: v for k, v in _for_system(part, system).items() if k != "systems"}))
        for part in parts
        if system in part.get("systems", (system,))
    )
    return Component(**_tuples(values))


def _for_system(entry: dict[str, Any], system: str) -> dict[str, Any]:
    """Take the value for this system where a value differs by system."""
    return {k: v.get(system, "") if isinstance(v, dict) else v for k, v in entry.items()}


def _tuples(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: tuple(v) if isinstance(v, list) else v for k, v in entry.items()}


# --- what is in the package ------------------------------------------------------------------


@dataclass
class Bundle:
    """The program files and Python packages of a package, by the names of components.toml."""

    root: Path
    system: str = "linux"
    programs: list[str] = field(default_factory=list)  # below _internal
    outside: list[str] = field(default_factory=list)  # program files not made by PyInstaller
    packages: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)


def read_bundle(root: Path) -> Bundle:
    """Walk through a package."""
    if not (root / INTERNAL).is_dir():
        raise NoticeError(f"{root} is not a package of MediaSift: it has no folder {INTERNAL}")
    bundle = Bundle(root)
    own = 0
    for file in _files(bundle):
        name = file.relative_to(root).as_posix()
        if not is_program(file):
            continue
        if file.suffix.lower() == ".exe":
            bundle.system = "windows"
        if name.startswith(f"{INTERNAL}/"):
            bundle.programs.append(name.removeprefix(f"{INTERNAL}/"))
        elif has_archive(data := file.read_bytes()):
            own += 1
            _add_packages(bundle, name, data)
        else:
            bundle.outside.append(name)
    if not own:
        bundle.problems.append("there is no program made by PyInstaller in the package")
    _add_base_library(bundle)
    return bundle


def _files(bundle: Bundle) -> Iterator[Path]:
    """Every file once: links to a file in the package are only another name for it."""
    root = bundle.root.resolve()
    for path in sorted(bundle.root.rglob("*")):
        if path.is_symlink():
            if not path.exists() or not path.resolve().is_relative_to(root):
                name = path.relative_to(bundle.root).as_posix()
                bundle.problems.append(f"{name}: a link to something outside the package")
        elif path.is_file():
            yield path


def is_program(file: Path) -> bool:
    """Whether the system would run or load this file. The name alone could hide one."""
    if any(fnmatchcase(file.name.lower(), pattern) for pattern in PROGRAM_NAMES):
        return True
    with file.open("rb") as opened:
        return opened.read(4).startswith(PROGRAM_STARTS)


def _add_packages(bundle: Bundle, name: str, program: bytes) -> None:
    try:
        entries = list(read_archive(program))
    except ArchiveError as error:
        bundle.problems.append(f"{name}: {error}")
        return
    for entry in entries:
        # The scripts are the starts of our own programs, and PyInstaller's.
        if not entry.is_script or entry.name.startswith("pyi"):
            bundle.packages.add(entry.name.split(".")[0])


def _add_base_library(bundle: Bundle) -> None:
    library = bundle.root / INTERNAL / "base_library.zip"
    if library.is_file():
        with zipfile.ZipFile(library) as opened:
            names = opened.namelist()
        bundle.packages |= {re.split(r"[/.]", name)[0] for name in names}


def matches(path: str, pattern: str) -> bool:
    """Whether ``pattern`` fits: ``*`` stays within one folder, ``**`` is any number of them."""
    return _match(path.lower().split("/"), pattern.lower().split("/"))


def _match(parts: list[str], patterns: list[str]) -> bool:
    if not patterns:
        return not parts
    if patterns[0] == "**":
        return any(_match(parts[i:], patterns[1:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatchcase(parts[0], patterns[0]) and _match(parts[1:], patterns[1:])


# --- finding the component of everything -------------------------------------------------------


@dataclass
class Found:
    """The components that are in the package, each with its files, and what is wrong."""

    components: dict[str, list[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def find_components(bundle: Bundle, table: Table, *, appimage: bool = False) -> Found:
    """Give every program file and Python package to a component, or name it as a problem."""
    found = Found(problems=list(bundle.problems))
    for name in bundle.outside:
        found.problems.append(f"{name}: a program that does not belong in the package")
    for name in bundle.programs:
        _place_file(name, table, found)
    for name in sorted(bundle.packages):
        _place_package(name, table, found)
    for component in table.components:
        if component.beside in bundle.programs or (component.appimage and appimage):
            found.components.setdefault(component.name, [])
    _check_licences(table, found)
    return found


def _place_file(name: str, table: Table, found: Found) -> None:
    base = name.rsplit("/", 1)[-1]
    for refused in table.refused:
        if any(matches(base, pattern) for pattern in refused.files):
            found.problems.append(f"{name}: must not be in the package: {refused.why}")
            return
    owners = [c for c in table.components if any(matches(name, p) for p in c.files)]
    if len(owners) == 1:
        found.components.setdefault(owners[0].name, []).append(name)
    elif owners:
        both = " and ".join(owner.name for owner in owners)
        found.problems.append(f"{name}: belongs to {both} in components.toml, it must be one")
    else:
        found.problems.append(f"{name}: belongs to no known component ({HOW_TO_ADD})")


def _place_package(name: str, table: Table, found: Found) -> None:
    for refused in table.refused:
        if name in refused.packages:
            found.problems.append(
                f"Python package {name}: must not be in the package: {refused.why}"
            )
            return
    if name == "mediasift":
        return
    for component in table.components:
        if any(fnmatchcase(name, pattern) for pattern in component.packages):
            found.components.setdefault(component.name, [])
            return
    if name in sys.stdlib_module_names or name.startswith("_sysconfigdata_"):
        return
    found.problems.append(f"Python package {name}: belongs to no known component ({HOW_TO_ADD})")


def _check_licences(table: Table, found: Found) -> None:
    for component in _present(table, found):
        owners: list[Component | Part] = [component, *component.parts]
        for owner in owners:
            for licence in owner.licences:
                if licence not in table.allowed:
                    found.problems.append(f"{owner.name}: we may not ship the licence {licence}")
            if not owner.licences:
                found.problems.append(f"{owner.name}: has no licence in components.toml")


def _present(table: Table, found: Found) -> list[Component]:
    return [component for component in table.components if component.name in found.components]


# --- facts about what is installed ------------------------------------------------------------


@dataclass(frozen=True)
class SystemPackage:
    """What the package manager of the system says about a library."""

    name: str
    source: str
    version: str
    text: str


class Installed(Protocol):
    """Where versions and licence texts come from. Tests use a made-up one."""

    def version(self, distribution: str) -> str: ...
    def texts(self, distribution: str) -> dict[str, str]: ...
    def python_text(self) -> str: ...
    def probe(self, name: str) -> str: ...
    def original(self, name: str) -> Path | None: ...
    def system_package(self, name: str) -> SystemPackage: ...
    def common_text(self, name: str) -> str: ...


class ThisPython:
    """The Python that runs this, its packages, and the system below it."""

    def version(self, distribution: str) -> str:
        return self._distribution(distribution).version

    def texts(self, distribution: str) -> dict[str, str]:
        found = self._distribution(distribution)
        texts = {}
        for file in found.files or ():
            in_info = any(part.endswith(".dist-info") for part in file.parts[:-1])
            if in_info and _LICENCE_FILE.match(file.name) and "sboms" not in file.parts:
                name = "/".join(p for p in file.parts[1:] if p != "licenses")
                texts[name] = _read(Path(str(file.locate())))
        return texts

    @staticmethod
    def _distribution(name: str) -> importlib.metadata.Distribution:
        try:
            return importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            raise NoticeError(
                f"{name} is not installed here: run this with the Python that built the package"
            ) from None

    def python_text(self) -> str:
        folders = [Path(sys.base_prefix), Path(sysconfig.get_path("stdlib"))]
        for file in (folder / name for folder in folders for name in ("LICENSE.txt", "LICENSE")):
            if file.is_file():
                return _read(file)
        raise NoticeError("the licence file of this Python was not found")

    def probe(self, name: str) -> str:
        try:
            return str(_PROBES[name]())
        except (ImportError, AttributeError, KeyError, IndexError) as error:
            raise NoticeError(f"the version of {name} was not found out: {error!r}") from error

    def original(self, name: str) -> Path | None:
        """The installed file that a file of the package was copied from."""
        base, stdlib = Path(sys.base_prefix), Path(sysconfig.get_path("stdlib"))
        places = [
            Path(sysconfig.get_path("platlib")) / name,
            base / name,
            base / "DLLs" / name,
            stdlib.parent / name,
            base / "lib" / name,
        ]
        for place in places:
            if place.is_file():
                return place
        return self._system_library(name)

    @staticmethod
    def _system_library(name: str) -> Path | None:
        if sys.platform == "win32" or "/" in name:
            return None
        for folder in ("/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu", "/usr/lib", "/lib"):
            if (place := Path(folder) / name).is_file():
                return place.resolve()
        return None

    def system_package(self, name: str) -> SystemPackage:
        place = self._system_library(name)
        if place is None:
            raise NoticeError(f"{name}: not found on this system")
        package = _dpkg_owner(place)
        shown = _run("dpkg-query", "-W", "-f=${source:Package}\t${source:Version}", package)
        source, version = shown.split("\t")
        text = Path("/usr/share/doc") / package.split(":")[0] / "copyright"
        if not text.is_file():
            raise NoticeError(f"{name}: the package {package} has no licence file")
        return SystemPackage(package.split(":")[0], source, version, _read(text))

    def common_text(self, name: str) -> str:
        return _read(Path("/usr/share/common-licenses") / name)


def _dpkg_owner(file: Path) -> str:
    """The package of a file. Older systems list /usr/lib as /lib."""
    for name in (str(file), str(file).removeprefix("/usr")):
        try:
            return _run("dpkg", "-S", name).splitlines()[0].rsplit(": ", 1)[0].split(",")[0]
        except NoticeError:
            continue
    raise NoticeError(f"{file}: no installed package of the system has this file")


def _run(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise NoticeError(f"{' '.join(command)}: {error}") from error
    return done.stdout.strip()


def _read(file: Path) -> str:
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise NoticeError(f"{file}: {error}") from error
    return text.replace("\r\n", "\n").strip("\n") + "\n"


def _module(name: str) -> Any:
    return importlib.import_module(name)


def _heif(part: str) -> str:
    info = _module("pi_heif").libheif_info()
    if part == "libheif":
        return str(info["libheif"])
    return str(re.findall(r"version ([\d.]+)", info["decoders"]["libde265"])[0])


def _libraw() -> str:
    """LibRaw's version. Its optional parts under the GPL would show here."""
    rawpy = _module("rawpy")
    packs = [name for name, there in rawpy.flags.items() if "GPL" in name and there]
    if packs:
        raise NoticeError(f"LibRaw was built with parts under the GPL: {', '.join(packs)}")
    return ".".join(str(number) for number in rawpy.libraw_version)


def _openblas() -> str:
    config = _module("numpy").show_config("dicts")
    return str(config["Build Dependencies"]["blas"]["version"])


_PROBES = {
    "python": platform.python_version,
    "openssl": lambda: _module("ssl").OPENSSL_VERSION.split()[1],
    "sqlite": lambda: _module("sqlite3").sqlite_version,
    "zlib": lambda: _module("zlib").ZLIB_RUNTIME_VERSION,
    "expat": lambda: _module("pyexpat").EXPAT_VERSION.removeprefix("expat_"),
    "libmpdec": lambda: _module("_decimal").__libmpdec_version__,
    "libheif": lambda: _heif("libheif"),
    "libde265": lambda: _heif("libde265"),
    "libraw": _libraw,
    "openblas": _openblas,
}


def file_version(data: bytes) -> str:
    """The version number in a Windows file (its VS_FIXEDFILEINFO)."""
    at = data.find(struct.pack("<I", 0xFEEF04BD))
    if at < 0:
        raise NoticeError("has no version number inside")
    high, low = struct.unpack_from("<II", data, at + 8)
    return f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}"


# --- putting the facts together ---------------------------------------------------------------


@dataclass
class Described:
    """A component with everything the notice says about it."""

    component: Component
    files: list[str]
    version: str
    source: str
    texts: list[str] = field(default_factory=list)  # names below the folder of the texts
    parts: list[tuple[Part, str]] = field(default_factory=list)
    package: str = ""  # of the system, when a component comes from several

    @property
    def title(self) -> str:
        """The name to print, with the version."""
        name = self.component.name
        if self.package:
            name = name.replace(" (Ubuntu)", f": {self.package} (Ubuntu)")
        return f"{name} {self.version}".strip()


@dataclass
class Texts:
    """The licence texts for the package, each kept once."""

    files: dict[str, str] = field(default_factory=dict)
    common: dict[str, str] = field(default_factory=dict)  # Ubuntu's name for a text: the file

    def add(self, name: str, text: str) -> str:
        """Keep ``text`` and return its file name: that of the same text when it is there."""
        squeezed = " ".join(text.split())
        for known, other in self.files.items():
            if " ".join(other.split()) == squeezed:
                return known
        while name in self.files:
            stem, _, suffix = name.rpartition(".")
            name = f"{stem}-2.{suffix}"
        self.files[name] = text
        return name


class Describer:
    """Finds version, source and texts of each component; collects what is wrong."""

    def __init__(self, bundle: Bundle, installed: Installed) -> None:
        self.bundle = bundle
        self.installed = installed
        self.texts = Texts()
        self.problems: list[str] = []

    def describe(self, table: Table, found: Found) -> list[Described]:
        described = []
        for component in _present(table, found):
            try:
                described += self._one(component, found.components[component.name])
            except NoticeError as error:
                self.problems.append(f"{component.name}: {error}")
        self._add_common_texts()
        return described

    def _one(self, component: Component, files: list[str]) -> list[Described]:
        if component.is_from_system:
            return self._from_system(component, files)
        self._check_originals(component, files)
        version = self._version(component.version, files)
        if component.reviewed and version not in component.reviewed:
            raise NoticeError(f"nobody has looked at what version {version} contains; {HOW_TO_ADD}")
        one = Described(component, files, version, component.source.format(version=version))
        one.texts = [self._text(name) for name in component.texts]
        one.parts = [(part, self._version(part.version, files)) for part in component.parts]
        return [one]

    def _from_system(self, component: Component, files: list[str]) -> list[Described]:
        """One entry for each source package: its version, its source and its licence file."""
        by_source: dict[tuple[str, str], Described] = {}
        kept = [self._text(name) for name in component.texts]
        for name in files:
            self._check_original(name)
            package = self.installed.system_package(name)
            key = (package.source, package.version)
            if key not in by_source:
                address = f"https://launchpad.net/ubuntu/+source/{package.source}/{package.version}"
                by_source[key] = Described(component, [], package.version, address, list(kept))
            one = by_source[key]
            one.files.append(name)
            text = self.texts.add(f"ubuntu/{package.source}.txt", package.text)
            if text not in one.texts:
                one.texts.append(text)
        if len(by_source) > 1:
            for (source, _), one in by_source.items():
                one.package = source
        return list(by_source.values())

    def _check_originals(self, component: Component, files: list[str]) -> None:
        if component.version.startswith(("dist:", "probe:")):
            for name in files:
                self._check_original(name)

    def _check_original(self, name: str) -> None:
        """The version is asked from what is installed, so the file must come from there."""
        original = self.installed.original(name)
        file = self.bundle.root / INTERNAL / name
        if original is None or original.read_bytes() != file.read_bytes():
            raise NoticeError(
                f"{name} is not the file that is installed here:"
                " run this with the Python that built the package"
            )

    def _version(self, how: str, files: list[str]) -> str:
        kind, _, name = how.partition(":")
        if kind == "dist":
            return self.installed.version(name)
        if kind == "probe":
            return self.installed.probe(name)
        if how == "file":
            folder = self.bundle.root / INTERNAL
            return ", ".join(sorted({file_version((folder / f).read_bytes()) for f in files}))
        return how

    def _text(self, name: str) -> str:
        kind, _, what = name.partition(":")
        if kind == "kept":
            return self.texts.add(what, _read(KEPT_TEXTS / what))
        if kind == "python":
            return self.texts.add("python.txt", self.installed.python_text())
        texts = self.installed.texts(what)
        if not texts:
            raise NoticeError(f"the installed {what} has no licence text")
        if len(texts) == 1:
            return self.texts.add(f"{what}.txt", next(iter(texts.values())))
        joined = "\n\n".join(f"##### {file} #####\n\n{text}" for file, text in texts.items())
        return self.texts.add(f"{what}.txt", joined)

    def _add_common_texts(self) -> None:
        """Ubuntu's files name well-known licences by a path that only Ubuntu has."""
        named = {n for text in list(self.texts.files.values()) for n in _COMMON.findall(text)}
        for name in sorted(named):
            try:
                text = self.installed.common_text(name)
            except NoticeError as error:
                self.problems.append(str(error))
                continue
            self.texts.common[name] = self.texts.add(f"ubuntu/common/{name}.txt", text)


# --- writing ------------------------------------------------------------------------------------

_INTRO = """\
MediaSift {version}: licences of what is in this package
{line}

MediaSift is Copyright (c) 2026 Ahmed Ragab, under the MIT licence: see {licence}.

This package also contains free software of other authors, so that nothing else has to be
installed. This file says what it is, under which licence each part is used, and where its source
is. The full texts of the licences are in the folder "{texts}". ffmpeg is not in this package.
"""

_LGPL = """\
{title}
{line}

These libraries are used under the GNU Lesser General Public License (LGPL). Its texts are in
{texts}/LGPL-3.0.txt, {texts}/GPL-3.0.txt (which the LGPL 3 builds on) and {texts}/LGPL-2.1.txt.
Those marked "or later" are passed on under version 3.

{names}
They were not changed for MediaSift. They are files of their own, listed further down, and you may
replace each of them with a version you have changed:

1. Get the source of the version named below from the address beside it. How MediaSift puts the
   package together is public too: https://github.com/Ahmed41022/mediasift (the folder packaging).
2. Change it, and build it for the same system, so that it offers the same functions.
3. Put your file in the place of the old one, below the folder "{internal}" beside the program,
   under the same name. MediaSift does not check these files and will use yours.
{appimage}
You may also take the programs apart as far as you need it to find errors in such changes.
"""

_APPIMAGE_LGPL = """
In an AppImage, unpack it first: MediaSift-...AppImage --appimage-extract makes the folder
squashfs-root. Change the file in there and start squashfs-root/AppRun, or pack it again with
appimagetool.
"""


def own_version() -> str:
    """The version of the checkout."""
    text = (ROOT / "src" / "mediasift" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "([^"]+)"', text)
    if found is None:
        raise NoticeError("src/mediasift/__init__.py has no version")
    return found[1]


def notice_text(described: list[Described], texts: Texts, system: str) -> str:
    """The whole of THIRD-PARTY-NOTICES.txt."""
    title = f"MediaSift {own_version()}: licences of what is in this package"
    intro = _INTRO.format(
        version=own_version(), line="=" * len(title), licence=LICENCE, texts=TEXTS
    )
    sections = [intro, _overview(described)]
    if any(one.component.lgpl for one in described):
        sections.append(_lgpl_section(described, system))
    sections.append(_heading("ALL PARTS") + "\n" + "\n".join(_entry(one) for one in described))
    if texts.common:
        sections.append(_common_section(texts))
    return "\n\n".join(section.strip("\n") + "\n" for section in sections)


def _heading(title: str) -> str:
    return f"{title}\n{'-' * len(title)}\n"


def _overview(described: Iterable[Described]) -> str:
    """One line for each part. What is in brackets in a name, and lists of versions, come later."""
    rows = [
        (
            re.sub(r" \([^()]*\)$", "", one.title.removesuffix(one.version).strip()),
            "several" if "," in one.version else one.version,
            ", ".join(one.component.licences),
        )
        for one in described
    ]
    names, versions = (max((len(row[i]) for row in rows), default=0) for i in (0, 1))
    lines = [f"{name:<{names}}  {version:<{versions}}  {rest}" for name, version, rest in rows]
    return _heading("OVERVIEW") + "\n" + "\n".join(lines)


def _lgpl_section(described: Iterable[Described], system: str) -> str:
    title = "LIBRARIES YOU MAY REPLACE (LGPL)"
    names = "".join(
        f"  {one.title}  ({_lgpl_name(one.component)})\n" for one in described if one.component.lgpl
    )
    return _LGPL.format(
        title=title,
        line="-" * len(title),
        texts=TEXTS,
        names=names,
        internal=INTERNAL,
        appimage=_APPIMAGE_LGPL if system == "linux" else "",
    )


def _lgpl_name(component: Component) -> str:
    return next(name for name in component.licences if name.startswith("LGPL"))


def _entry(one: Described) -> str:
    component = one.component
    lines = [one.title]
    lines += _field("Licence", ", ".join(component.licences))
    if component.offered:
        lines += _field("Offered as", component.offered)
    lines += _field("Copyright", component.copyright)
    lines += _field("Home page", component.home)
    if one.source:
        lines += _field("Source", one.source)
    if one.files:
        lines += _field("Files", ", ".join(_short_list(one.files)))
    if one.texts:
        lines += _field("Full texts", ", ".join(f"{TEXTS}/{name}" for name in one.texts))
    if component.replace:
        lines += _field("To replace", component.replace)
    if component.note:
        lines += _field("Note", component.note)
    for part, version in one.parts:
        lines += _part(part, version)
    return "\n".join(lines) + "\n"


def _part(part: Part, version: str) -> list[str]:
    name = f"{part.name} {version}".strip()
    offered = f" (offered as {part.offered})" if part.offered else ""
    what = f"{name}: {', '.join(part.licences)}{offered}. {part.copyright}. {part.home}"
    return _wrap(what.replace("..", "."), first="    + ", rest="      ")


def _short_list(files: list[str]) -> list[str]:
    """The files, with one line for a folder of many (NumPy and Python have dozens)."""
    folders: dict[str, list[str]] = {}
    for name in files:
        folders.setdefault(name.rpartition("/")[0], []).append(name)
    shown: list[str] = []
    for folder, names in folders.items():
        many = len(names) > 12 and folder
        shown += [f"{len(names)} files in {folder}"] if many else names
    return shown


def _field(name: str, value: str) -> list[str]:
    return _wrap(value, first=f"    {name + ':':<12}", rest=" " * 16)


def _wrap(text: str, *, first: str, rest: str) -> list[str]:
    """Break at spaces only, so that addresses and file names stay whole."""
    lines, line = [], first
    for word in text.split():
        if len(line) + 1 + len(word) > WIDTH and line.strip() and line not in (first, rest):
            lines.append(line)
            line = rest
        starts = line in (first, rest) and (not line or line.endswith(" "))
        line += word if starts else f" {word}"
    return [*lines, line]


def _common_section(texts: Texts) -> str:
    said = (
        "The files in licenses/ubuntu come from the packages of the system this was built on. "
        "Where they name a file in /usr/share/common-licenses, its text is here:"
    )
    lines = _wrap(said, first="", rest="")
    lines += [f"  {name:<12} {TEXTS}/{file}" for name, file in texts.common.items()]
    return _heading("TEXTS NAMED IN THE FILES OF UBUNTU") + "\n" + "\n".join(lines)


def write(root: Path, notice: str, texts: Texts) -> None:
    """Put the notices into the package, in the place of older ones."""
    folder = root / TEXTS
    if folder.is_dir():
        shutil.rmtree(folder)
    _write_texts(folder, texts)
    _write_file(root / LICENCE, _read(ROOT / "LICENSE"))
    _write_file(root / NOTICE, notice)


def _write_texts(folder: Path, texts: Texts) -> None:
    for name, text in texts.files.items():
        _write_file(folder / name, text)


def _write_file(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8", newline="\n")


# --- the two ways to run it ---------------------------------------------------------------------


def add_notices(
    root: Path,
    *,
    appimage: bool = False,
    installed: Installed | None = None,
    table_file: Path = COMPONENTS,
) -> list[str]:
    """Check the package and write its notices. Returns the problems; then nothing is written."""
    try:
        bundle = read_bundle(root)
        table = read_table(table_file, bundle.system)
    except NoticeError as error:
        return [str(error)]
    if appimage and (root / NOTICE).is_file():
        return _add_appimage(bundle, table)
    found = find_components(bundle, table, appimage=appimage)
    describer = Describer(bundle, installed or ThisPython())
    described = describer.describe(table, found)
    problems = found.problems + describer.problems
    if not problems:
        write(root, notice_text(described, describer.texts, bundle.system), describer.texts)
    return problems


def _add_appimage(bundle: Bundle, table: Table) -> list[str]:
    """Add the start program of an AppImage to notices that are there already."""
    bundle.packages.clear()  # looked at when the package was built, with its own Python
    found = find_components(bundle, table, appimage=True)
    describer = Describer(bundle, ThisPython())
    for component in table.components:
        if component.appimage:
            described = describer.describe(
                Table(table.allowed, (), (component,)), Found({component.name: []})
            )
    problems = found.problems + describer.problems
    if not problems:
        notice = bundle.root / NOTICE
        before = notice.read_text(encoding="utf-8").split(_APPIMAGE_START)[0].rstrip("\n")
        line = "-" * len(_APPIMAGE_START.strip())
        entries = "\n".join(_entry(one) for one in described)
        _write_file(notice, f"{before}{_APPIMAGE_START}{line}\n\n{entries}")
        _write_texts(bundle.root / TEXTS, describer.texts)
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Write the licence notices into a package.")
    parser.add_argument("bundle", type=Path, help="the folder with the programs")
    parser.add_argument(
        "--appimage", action="store_true", help="also name the start program of an AppImage"
    )
    args = parser.parse_args()
    problems = add_notices(args.bundle, appimage=args.appimage)
    for problem in problems:
        print(f"notices: {problem}", file=sys.stderr)
    if problems:
        print(f"notices: {len(problems)} problems, nothing was written", file=sys.stderr)
        return 1
    print(args.bundle / NOTICE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
