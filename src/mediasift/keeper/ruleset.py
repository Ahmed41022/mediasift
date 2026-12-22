"""Rule sets the user can edit: what may be changed about the built-in rules, and where it is kept.

The rules themselves stay in code. A :class:`RuleSet` takes the built-in engine of a kind of
group as data, lays the user's :class:`RuleChanges` over it and builds the engine to use. A new
or renamed rule therefore needs one entry here, in :data:`RULE_TEXTS`, and nothing else.

**What can be changed.** The rules come in two sorts, and each has only the choices that mean
something for it:

- rules *in order* (a hard rule: quality, mostly) come each before everything after them. They
  are ``normal``, ``off``, or ``first``: before the others of their sort;
- rules *weighed together* are ``off``, ``low``, ``normal`` or ``high`` (:data:`FACTORS`).

``normal`` is always exactly the built-in rule. Folders can be preferred, avoided or neither, and
one switch puts them before quality. What protects files cannot be changed: see
:data:`WHY_FIXED` and :data:`NOTES`. What may be removed at all is not decided by any rule but in
``match.decisions``, and the user's own decisions win over every rule.

**Where it is kept.** ``rules.json`` in the library folder (:class:`RuleStore`) holds only what
differs from the built-in rules, so that better defaults reach everyone. A file that cannot be
understood is an error, never a silent return to the built-in rules: a wrong keeper loses the
better file.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType

from mediasift.core import paths
from mediasift.core.config import KeeperSettings
from mediasift.core.errors import ConfigError, LibraryError
from mediasift.core.types import Choice, DecisionSource, MatchGroup, MatchKind, Root
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.keeper.engine import Candidate, GroupRule, KeeperEngine, Ranked, RuleLead
from mediasift.keeper.rules import DEFAULT_AVOID, DEFAULT_PREFER, FolderPatterns
from mediasift.match import decisions as matching

OFF, LOW, NORMAL, HIGH, FIRST = "off", "low", "normal", "high", "first"
FACTORS: Mapping[str, float] = MappingProxyType({OFF: 0.0, LOW: 0.5, NORMAL: 1.0, HIGH: 2.0})
"""How often a weighed rule counts at each level. The only place where levels are numbers."""
WEIGHED_LEVELS = (OFF, LOW, NORMAL, HIGH)
ORDERED_LEVELS = (OFF, NORMAL, FIRST)

PREFER, AVOID, NEUTRAL = "prefer", "avoid", "neutral"
PLACES = (PREFER, AVOID, NEUTRAL)
BUILT_IN, CONFIG, RULES = "built-in", "config", "rules"
"""Where a folder's place comes from: the program, ``[keeper]`` in ``config.toml``, or the rules
the user edited, which win over the other two."""

RULES_FILE = "rules.json"
DAMAGED_FILE = "rules.damaged.json"
FORMAT = 1
RESET_HINT = (
    'Correct the file, or go back to the built-in rules with "mediasift rules --reset" '
    f"(it keeps a copy, {DAMAGED_FILE})"
)

STAGE_PREVIEW = "trying the rules"
MAX_EXAMPLES = 50

_AVOID_RULE, _PREFER_RULE = "avoid_folder", "prefer_folder"
_FOLDER_RULES = (_AVOID_RULE, _PREFER_RULE)
_TIE_BREAKERS = frozenset({"larger_picture", "more_bits"})
"""Quality rules without the care of the others (an enlarged copy, another codec), meant for
files that nothing else tells apart. Put first they would undo that care."""


# --------------------------------------------------------------------------- what people read


@dataclass(frozen=True, slots=True)
class RuleText:
    """A rule in plain words. ``cost``: what turning it off can cost, when that is a file."""

    title: str
    text: str
    cost: str = ""


RULE_TEXTS: Mapping[str, RuleText] = MappingProxyType(
    {
        # every kind
        "read_only": RuleText("Read-only folders", "A file in a read-only folder is kept first."),
        _AVOID_RULE: RuleText(
            "Folders to avoid",
            "A file in a folder of copies, such as a chat app's or Downloads, is given up first.",
        ),
        _PREFER_RULE: RuleText(
            "Preferred folders",
            "A file in a folder where originals live, such as Camera or Pictures, is kept first.",
        ),
        "root_rank": RuleText(
            "Rank of your library folders",
            "A file in the library folder with the higher rank is kept first.",
        ),
        "hard_link": RuleText(
            "Files with several names",
            "A file that has other names (hard links) is kept first: removing one frees nothing.",
        ),
        "name": RuleText(
            "File name",
            "A name given by a camera, a recorder or an app comes before one that marks a copy.",
        ),
        "oldest": RuleText("Date", "The file taken first, or else changed first, is kept."),
        "shallow_path": RuleText(
            "Shorter path", "A file near the top of its folder is kept before a buried one."
        ),
        # pictures
        "lesser_copy": RuleText(
            "Plainly better picture",
            "A picture that is clearly better in one thing and worse in nothing is kept, "
            "wherever it lies.",
            "A good folder, name and date together can then win over the better picture.",
        ),
        "resolution": RuleText("Picture size", "The picture with more pixels is kept."),
        "jpeg_quality": RuleText("JPEG quality", "The less compressed JPEG is kept."),
        "sharpness": RuleText("Sharpness", "The sharper picture is kept."),
        "metadata": RuleText(
            "Camera facts", "The picture that still has its date, camera and place is kept."
        ),
        "bytes_per_pixel": RuleText(
            "Detail for each pixel", "The JPEG that stores more for each pixel is kept."
        ),
        "exposure": RuleText(
            "Exposure", "The picture with fewer burnt-out and pitch-black parts is kept."
        ),
        "format": RuleText(
            "File format", "Camera raw, HEIC, PNG and TIFF come before JPEG and WebP."
        ),
        # videos
        "sound_track": RuleText(
            "Has sound",
            "A video with its sound comes before a silent copy.",
            "A silent copy can then be kept; one with sound is still left for you to decide.",
        ),
        "video_resolution": RuleText(
            "Picture size",
            "The larger picture is kept, unless it was only blown up from a smaller one.",
            "A copy scaled down for sharing can then be kept instead of the full-size original.",
        ),
        "frame_rate": RuleText(
            "Smooth motion",
            "A video with twice the pictures a second is kept.",
            "A copy that lost half of its motion can then be kept.",
        ),
        "colour": RuleText(
            "HDR and 10-bit colour",
            "A video with HDR or 10-bit colour comes before a copy made for older screens.",
            "A copy that lost its HDR colour, which cannot be brought back, can then be kept.",
        ),
        "bitrate": RuleText(
            "Picture quality",
            "The video with clearly more bits a second is kept, made comparable across codecs.",
            "A copy squeezed hard by a chat app can then be kept instead of the original.",
        ),
        "video_facts": RuleText(
            "Camera facts",
            "The video that still has its camera, place and date is kept.",
            "The copy that is kept may then no longer say when and where it was taken.",
        ),
        "video_length": RuleText(
            "Clearly longer",
            "A video that is longer by half a second or more is kept.",
            "A copy with a piece cut off, up to a second, can then be kept.",
        ),
        "larger_picture": RuleText(
            "Any larger picture",
            "When quality is otherwise equal, the larger picture is kept.",
            "Which of two such files is kept is then left to folders, names and dates.",
        ),
        "more_bits": RuleText(
            "Any higher bit rate",
            "When quality is otherwise equal, the higher bit rate is kept.",
            "Which of two such files is kept is then left to folders, names and dates.",
        ),
        "duration": RuleText("Length", "The longer video is kept, to a tenth of a second."),
        # sounds
        "lossless": RuleText(
            "Lossless",
            "A lossless file (FLAC, ALAC, WAV) comes before a compressed one.",
            "An MP3 can then be kept instead of the lossless original.",
        ),
        "sound_quality": RuleText(
            "Sound quality",
            "The copy that kept more of the sound is kept: its bit rate, made comparable "
            "across codecs, and what is heard in it.",
            "A copy with a poorer sound can then be kept.",
        ),
        "sound_tags": RuleText(
            "Tags and cover",
            "The copy with more usable tags and a cover is kept.",
            "A copy that no longer says what it is can then be kept.",
        ),
    }
)
"""Every rule by its name, which is its stable code: interfaces translate by it."""

WHY_FIXED: Mapping[str, str] = MappingProxyType(
    {
        "read_only": "a file there cannot be removed anyway, so it has to be the one that stays",
        "duration": "the other files are parts of the longest video",
    }
)
"""Why a rule cannot be changed, where the reason is the rule's own."""

NOTES: Mapping[MatchKind, str] = MappingProxyType(
    {
        MatchKind.EXACT: "These files hold the same data, so only their place, name and date "
        "can tell them apart.",
        MatchKind.BURST: "The rules only say which shot looks best: nothing in a burst is ever "
        "marked for removal by itself.",
        MatchKind.VIDEO_CLIP: "The full video is always kept and every clip is left for you to "
        "decide, so no rule can change anything here.",
        MatchKind.AUDIO_TAGS: "Only the tags of these files are alike: every one is left for you "
        "to decide, so no rule can change anything here.",
    }
)
LOCKED_KINDS = frozenset({MatchKind.VIDEO_CLIP, MatchKind.AUDIO_TAGS})
"""Kinds whose decisions do not depend on the rules (``match.decisions``). Offering choices that
do nothing would only mislead."""


# --------------------------------------------------------------------------- changes


@dataclass(frozen=True, slots=True)
class RuleChanges:
    """What the user changed, or wants to change, about the rules of one kind of group.

    ``levels``: a level by rule name. ``folders``: ``prefer``, ``avoid`` or ``neutral`` by folder,
    written as in ``config.toml``: a name (``Camera``), a pattern (``WhatsApp*``) or a path
    (``Photos/Saved``). ``folders_first``: preferred and avoided folders come before quality.

    As a request, whatever is not mentioned stays as it is, and ``normal`` goes back to the
    built-in rule. As stored, it holds only what differs.
    """

    levels: Mapping[str, str] = field(default_factory=dict)
    folders: Mapping[str, str] = field(default_factory=dict)
    folders_first: bool | None = None

    def __bool__(self) -> bool:
        return bool(self.levels or self.folders or self.folders_first)


@dataclass(frozen=True, slots=True)
class RuleInfo:
    """One rule for people. ``code`` is stable: interfaces translate by it.

    ``ordered``: the rule comes before everything after it; else it is weighed together with the
    other rules that are not. ``levels`` are the ones it can have, just the present one when it
    is ``fixed`` (``why_fixed`` says why). ``cost``: what turning it off can cost.
    """

    code: str
    title: str
    text: str
    cost: str
    ordered: bool
    level: str
    built_in_level: str
    levels: tuple[str, ...]
    fixed: bool = False
    why_fixed: str = ""


@dataclass(frozen=True, slots=True)
class FolderInfo:
    """A folder name or pattern, its ``place`` (prefer, avoid, neutral) and the ``source`` of it
    (built-in, config, rules). ``neutral`` ones are on a list that the user took them off."""

    name: str
    place: str
    source: str


@dataclass(frozen=True, slots=True)
class RuleSetInfo:
    """The rules of a kind in the order in force. ``note`` says what is special about the kind.

    ``editable`` is False where no rule can change what is suggested. ``changed``: something
    differs from the built-in rules (folders from ``config.toml`` do not count).
    """

    kind: str
    rules: tuple[RuleInfo, ...]
    folders: tuple[FolderInfo, ...]
    folders_first: bool
    editable: bool
    changed: bool
    note: str = ""

    def folder_names(self, place: str) -> tuple[str, ...]:
        """The folders in ``place``, as written."""
        return tuple(folder.name for folder in self.folders if folder.place == place)


@dataclass(frozen=True, slots=True)
class _Placed:
    """A built-in rule with the place and level it has now."""

    rule: GroupRule
    weight: float
    level: str
    fixed: bool = False


BuiltIn = Callable[[MatchKind, KeeperSettings | None], KeeperEngine]


class RuleSet:
    """The rules of one kind of group: the built-in ones, with ``changes`` laid over them.

    ``built_in`` gives the built-in engine of a kind (``keeper.built_in_engine``) and
    ``settings`` the folders of ``config.toml``. Raises ``ConfigError`` for changes that are not
    possible.
    """

    def __init__(
        self,
        kind: MatchKind,
        built_in: BuiltIn,
        settings: KeeperSettings | None = None,
        changes: RuleChanges | None = None,
    ) -> None:
        self.kind = kind
        self.changes = changes if changes is not None else RuleChanges()
        self._built_in = built_in
        self._settings = settings or KeeperSettings()
        self._check(self.changes)

    # --- changing ---

    def changed_by(self, request: RuleChanges) -> RuleSet:
        """This set with ``request`` applied: all of it, or a ``ConfigError``."""
        self._check(request)
        levels = {**self.changes.levels, **request.levels}
        folders = {_key(name): (name, place) for name, place in self.changes.folders.items()}
        folders |= {_key(name): (name, place) for name, place in request.folders.items()}
        first = self.changes.folders_first
        if request.folders_first is not None:
            first = request.folders_first
        without = _places(self._settings, {})
        kept = RuleChanges(
            {code: level for code, level in levels.items() if level != NORMAL},
            {
                name: place
                for key, (name, place) in folders.items()
                if place != _place_of(key, without)
            },
            True if first else None,
        )
        return RuleSet(self.kind, self._built_in, self._settings, kept)

    def _check(self, changes: RuleChanges) -> None:
        if changes and self.kind in LOCKED_KINDS:
            raise ConfigError(f"the rules of {self.kind.value} are fixed. {NOTES[self.kind]}")
        base = self._built_in(self.kind, None)
        choices = {rule.name: self._levels(rule.name, base) for rule in _rules_of(base)}
        for code, level in changes.levels.items():
            if code not in choices:
                known = ", ".join(name for name in choices if not self._fixed(name))
                raise ConfigError(
                    f"{self.kind.value} has no rule {code!r} (a newer version or an add-on may "
                    f"have one). Its rules: {known}"
                )
            if self._fixed(code):
                raise ConfigError(f"the rule {code} cannot be changed: {self._why_fixed(code)}")
            if level not in choices[code]:
                allowed = ", ".join(choices[code])
                raise ConfigError(f"the rule {code} can be {allowed}, not {level!r}")
        _check_folders(changes.folders)

    def _fixed(self, code: str) -> bool:
        return code == "read_only" or self.kind in LOCKED_KINDS

    def _why_fixed(self, code: str) -> str:
        return WHY_FIXED[code] if code in WHY_FIXED else NOTES[self.kind]

    def _levels(self, code: str, base: KeeperEngine) -> tuple[str, ...]:
        if self._fixed(code):
            return (NORMAL,)
        if code not in {rule.name for rule in base.hard}:
            return WEIGHED_LEVELS
        others = [rule for rule in base.hard if not self._fixed(rule.name)]
        if len(others) < 2 or code in _TIE_BREAKERS or code in _FOLDER_RULES:
            return (OFF, NORMAL)  # there is nothing to be before, or it must not be
        return ORDERED_LEVELS

    # --- using ---

    def engine(self) -> KeeperEngine:
        """The engine that suggests what to keep. Rules that are off are not in it at all."""
        hard, soft = self._arranged(self._base())
        return KeeperEngine(
            [(p.rule, p.weight * FACTORS[p.level]) for p in soft if self._in_force(p)],
            hard=[p.rule for p in hard if self._in_force(p)],
        )

    def _base(self) -> KeeperEngine:
        """The built-in engine with the folders in force."""
        if not self.changes.folders:
            return self._built_in(self.kind, self._settings)
        lists = replace(
            self._settings,
            prefer_folders=self._names(PREFER),
            avoid_folders=self._names(AVOID),
        )
        return self._built_in(self.kind, lists)

    def _names(self, place: str) -> tuple[str, ...]:
        found = _places(self._settings, self.changes.folders)
        return tuple(folder.name for folder in found if folder.place == place)

    def _in_force(self, placed: _Placed) -> bool:
        """Not off, and not about a list the user emptied: an empty list in the settings means
        the built-in one, which is not what they asked for."""
        if placed.level == OFF:
            return False
        code = placed.rule.name
        if code not in _FOLDER_RULES:
            return True
        return bool(self._names(PREFER if code == _PREFER_RULE else AVOID))

    def _arranged(self, base: KeeperEngine) -> tuple[list[_Placed], list[_Placed]]:
        """The hard rules in the order in force, and the soft ones; those that are off too."""

        def placed(rule: GroupRule, weight: float) -> _Placed:
            level = self.changes.levels.get(rule.name, NORMAL)
            return _Placed(rule, weight, level, self._fixed(rule.name))

        hard = [placed(rule, 0.0) for rule in base.hard]
        soft = [placed(rule, weight) for rule, weight in base.rules]
        fixed = [p for p in hard if p.fixed]
        # The sort is stable: two rules that are both "first" keep their built-in order.
        ordered = sorted((p for p in hard if not p.fixed), key=lambda p: p.level != FIRST)
        if self.changes.folders_first:
            by_name = {p.rule.name: p for p in (*ordered, *soft)}
            ahead = [by_name[code] for code in _FOLDER_RULES if code in by_name]
            ordered = ahead + [p for p in ordered if p not in ahead]
            soft = [p for p in soft if p not in ahead]
        return fixed + ordered, soft

    def info(self) -> RuleSetInfo:
        """The rules as people see them."""
        base = self._base()
        hard, soft = self._arranged(base)
        rules = [
            self._info(placed, ordered, base)
            for part, ordered in ((hard, True), (soft, False))
            for placed in part
        ]
        return RuleSetInfo(
            self.kind.value,
            tuple(rules),
            _places(self._settings, self.changes.folders),
            bool(self.changes.folders_first),
            self.kind not in LOCKED_KINDS,
            bool(self.changes),
            NOTES.get(self.kind, ""),
        )

    def _info(self, placed: _Placed, ordered: bool, base: KeeperEngine) -> RuleInfo:
        code = placed.rule.name
        words = RULE_TEXTS[code]
        return RuleInfo(
            code,
            words.title,
            words.text,
            "" if placed.fixed else words.cost,
            ordered,
            placed.level,
            NORMAL,
            self._levels(code, base),
            placed.fixed,
            self._why_fixed(code) if placed.fixed else "",
        )


def _rules_of(engine: KeeperEngine) -> list[GroupRule]:
    return [*engine.hard, *(rule for rule, _ in engine.rules)]


# --------------------------------------------------------------------------- folders


def _key(name: str) -> str:
    """The form in which two spellings of one folder pattern are equal, empty for no folder."""
    return "".join(FolderPatterns([name]).patterns)


def _check_folders(folders: Mapping[str, str]) -> None:
    seen: set[str] = set()
    for name, place in folders.items():
        key = _key(name)
        if not key or "\x00" in name:
            raise ConfigError(f"not the name of a folder: {name!r}")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            shown = paths.display_path(name)
            raise ConfigError(f"the folder name {shown} has characters that are no text") from None
        if place not in PLACES:
            raise ConfigError(f"a folder is one of {', '.join(PLACES)}, not {place!r}")
        if key in seen:
            raise ConfigError(f"the folder {name} is given twice")
        seen.add(key)


def _places(settings: KeeperSettings, changes: Mapping[str, str]) -> tuple[FolderInfo, ...]:
    """Every folder with a place: the lists of ``config.toml``, or the built-in one where a list
    is empty there, with the user's changes, which win for the folders they name."""
    own = {_key(name): place for name, place in changes.items()}
    found: list[FolderInfo] = []
    used: set[str] = set()
    for place, listed, built_in in (
        (PREFER, settings.prefer_folders, DEFAULT_PREFER),
        (AVOID, settings.avoid_folders, DEFAULT_AVOID),
    ):
        source = CONFIG if listed else BUILT_IN
        for name in listed or built_in:
            if own.get(_key(name), place) == place:
                found.append(FolderInfo(name, place, source))
                used.add(_key(name))
    found += [
        FolderInfo(name, place, RULES) for name, place in changes.items() if _key(name) not in used
    ]
    return tuple(found)


def _place_of(key: str, folders: Iterable[FolderInfo]) -> str | None:
    """Where a folder is; None when it is on both lists, which only ``config.toml`` can say."""
    places = {folder.place for folder in folders if _key(folder.name) == key}
    return NEUTRAL if not places else places.pop() if len(places) == 1 else None


# --------------------------------------------------------------------------- the file


class RuleStore:
    """The user's rule sets in ``rules.json``.

    Only the process that writes to the library may change it, so there is one writer. It is
    written beside the old file and then put in its place in one step: whatever goes wrong, the
    old rules or the new ones are there, never half of them.
    """

    def __init__(self, folder: Path, built_in: BuiltIn) -> None:
        self.path = folder / RULES_FILE
        self._built_in = built_in

    def load(self, *, without: MatchKind | None = None) -> dict[MatchKind, RuleChanges]:
        """The changes of every kind that has any. No file means none.

        Raises ``ConfigError`` for a file that is damaged, from a newer version, or names a rule
        that is not known. ``without`` leaves out what is stored for one kind, unread.
        """
        raw = self._read()
        if raw is None:
            return {}
        found: dict[MatchKind, RuleChanges] = {}
        try:
            for name, values in self._kinds(raw).items():
                if without is not None and name == without.value:
                    continue
                kind, changes = self._kind(name, values)
                if changes:
                    found[kind] = changes
        except _Newer:
            raise
        except (ConfigError, ValueError, RecursionError) as exc:
            shown = paths.display_path(self.path)
            problem = str(exc) if not isinstance(exc, RecursionError) else "nested too deeply"
            raise ConfigError(f"cannot use {shown}: {problem}. {RESET_HINT}") from exc
        return found

    def save(self, sets: Mapping[MatchKind, RuleChanges]) -> None:
        """Replace what is stored by ``sets``."""
        kinds = {kind.value: _to_json(sets[kind]) for kind in MatchKind if sets.get(kind)}
        document = {"format": FORMAT, "kinds": kinds}
        self._write(json.dumps(document, ensure_ascii=False, indent=2) + "\n")

    def reset(self, kind: MatchKind | None = None) -> None:
        """Forget the changes of a kind, or of every kind.

        For every kind it also works on a damaged file, of which it keeps a copy. A file from a
        newer version is left as it is.
        """
        raw = self._read()
        if raw is None:
            return
        if kind is not None:
            self.save(self.load(without=kind))
            return
        try:
            self.load()
        except _Newer:
            raise
        except ConfigError:
            self._keep_copy(raw)
        self.save({})

    # --- reading ---

    def _read(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            shown = paths.display_path(self.path)
            raise ConfigError(f"cannot read {shown}: {exc.strerror or exc}") from exc

    def _kinds(self, raw: bytes) -> Mapping[str, object]:
        # utf-8-sig: Windows editors like to add a byte order mark.
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_repeats)
        if not isinstance(data, dict):
            raise ConfigError("expected an object with format and kinds")
        version = data.get("format")
        if type(version) is not int or version < 1:
            raise ConfigError("it does not say which format it has")
        if version > FORMAT:
            raise _Newer(
                f"{paths.display_path(self.path)} was written by a newer version of MediaSift "
                f"(format {version}, this one knows {FORMAT}). Update MediaSift, or move the file "
                "away to use the built-in rules"
            )
        _known_keys("the file", data, ("format", "kinds"))
        return _object("kinds", data.get("kinds", {}))

    def _kind(self, name: str, values: object) -> tuple[MatchKind, RuleChanges]:
        if name not in {kind.value for kind in MatchKind}:
            raise ConfigError(f"there is no kind of group {name!r}")
        kind = MatchKind(name)
        parts = _object(name, values)
        _known_keys(name, parts, ("levels", "folders", "folders_first"))
        first = parts.get("folders_first")
        if first is not None and not isinstance(first, bool):
            raise ConfigError(f"{name}: folders_first is true or false")
        changes = RuleChanges(
            _texts(f"{name}: levels", parts.get("levels", {})),
            _texts(f"{name}: folders", parts.get("folders", {})),
            first,
        )
        RuleSet(kind, self._built_in, changes=changes)  # refuses what is not possible
        # "normal" written by hand is no change, and must not be shown as one.
        levels = {code: level for code, level in changes.levels.items() if level != NORMAL}
        return kind, replace(changes, levels=levels)

    # --- writing ---

    def _write(self, text: str) -> None:
        # Always the same name: what an earlier failure left behind is written over, and
        # nothing ever has to be deleted here.
        temp = self.path.with_name(RULES_FILE + ".tmp")
        try:
            with temp.open("w", encoding="utf-8", newline="\n") as file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, self.path)  # noqa: PTH105
        except OSError as exc:
            shown = paths.display_path(self.path)
            raise LibraryError(
                f"cannot write {shown}: {exc.strerror or exc}. The rules are as they were"
            ) from exc

    def _keep_copy(self, raw: bytes) -> None:
        copy = self.path.with_name(DAMAGED_FILE)
        try:
            copy.write_bytes(raw)
        except OSError as exc:
            shown = paths.display_path(copy)
            raise LibraryError(f"cannot write {shown}: {exc.strerror or exc}") from exc


class _Newer(ConfigError):
    """The file is from a newer version: it is not ours to judge, or to write over."""


def _to_json(changes: RuleChanges) -> dict[str, object]:
    parts: dict[str, object] = {
        "levels": dict(changes.levels),
        "folders": dict(changes.folders),
        "folders_first": changes.folders_first,
    }
    return {name: value for name, value in parts.items() if value}


def _no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """JSON would silently take the last of two equal names, which may not be the one meant."""
    found = dict(pairs)
    if len(found) != len(pairs):
        names = [name for name, _ in pairs]
        raise ValueError(f"{next(n for n in names if names.count(n) > 1)!r} is given twice")
    return found


def _object(what: str, value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"{what}: expected an object")
    return value


def _texts(what: str, value: object) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, item in _object(what, value).items():
        if not isinstance(item, str):
            raise ConfigError(f"{what}: {name!r} needs a text")
        found[name] = item
    return found


def _known_keys(what: str, found: Mapping[str, object], known: Sequence[str]) -> None:
    unknown = [name for name in found if name not in known]
    if unknown:
        raise ConfigError(f"{what}: {unknown[0]!r} is not known")


# --------------------------------------------------------------------------- trying rules


@dataclass(frozen=True, slots=True)
class KeptFile:
    """A file named by a preview."""

    file_id: int
    path: Path


@dataclass(frozen=True, slots=True)
class RuleExample:
    """A group that would keep another file: ``now``, ``then``, and ``why`` the second one.

    One of the two is None when a file is only kept as well, or no longer kept beside another.
    """

    group_id: int
    now: KeptFile | None
    then: KeptFile | None
    why: str


@dataclass(frozen=True, slots=True)
class RulePreview:
    """What ``suggest`` would change with other rules. Of ``groups``, each counts at most once:

    ``changed`` would keep another file than their present suggestion does; ``other_changes``
    keep the same files, but another file would be marked for removal, or no longer be;
    ``unsuggested`` have no suggestion yet to compare with; ``yours`` stay as they are and the
    user decided what is kept in them. The rest stay the same. ``examples`` are of ``changed``.
    """

    kind: str
    groups: int
    changed: int
    other_changes: int
    unsuggested: int
    yours: int
    examples: tuple[RuleExample, ...]


@dataclass(slots=True)
class _Tally:
    changed: int = 0
    other: int = 0
    unsuggested: int = 0
    yours: int = 0
    # group, the file kept now, the decision about the file kept then
    examples: list[tuple[int, int | None, Decision | None]] = field(default_factory=list)

    def add(
        self, group: MatchGroup, stored: Mapping[int, Decision], new: Sequence[Decision]
    ) -> None:
        own = {i: d for i, d in stored.items() if d.source is DecisionSource.USER}
        now = {i: d.choice for i, d in stored.items() if i not in own}
        # As storing them would: a member without a new decision keeps the one it has.
        then = {**now, **{d.file_id: d.choice for d in new}}
        kept_now = [i for i, choice in now.items() if choice is Choice.KEEP]
        kept_then = [i for i, choice in then.items() if choice is Choice.KEEP]
        if new and not now:
            self.unsuggested += 1
        elif set(kept_now) != set(kept_then):
            self.changed += 1
            if len(self.examples) < MAX_EXAMPLES:
                gone = min((i for i in kept_now if i not in kept_then), default=None)
                # The new decisions start with the keeper itself.
                come = next(
                    (d for d in new if d.choice is Choice.KEEP and d.file_id not in kept_now), None
                )
                self.examples.append((group.id, gone, come))
        elif now != then:
            self.other += 1
        elif any(d.choice is Choice.KEEP for d in own.values()) or len(own) == len(group.members):
            self.yours += 1


def preview(db: Database, kind: MatchKind, engine: KeeperEngine, job: JobContext) -> RulePreview:
    """What ``suggest_keepers`` would change with ``engine``. Writes nothing.

    The decisions come from the very function that ``suggest_keepers`` stores the results of, so
    the two cannot disagree.
    """
    repo = MatchesRepo(db)
    roots = {root.id: root for root in RootsRepo(db).list()}
    total, _ = repo.count_groups(kind)
    tally, summary = _Tally(), matching.SuggestSummary()
    with job.stage(STAGE_PREVIEW, total) as stage:
        for batch in matching.batches(repo.iter_groups(kind)):
            job.raise_if_cancelled()
            stored = repo.decisions_many(group.id for group in batch)
            new: defaultdict[int, list[Decision]] = defaultdict(list)
            for decision in matching.decide_batch(db, batch, roots, engine, summary):
                new[decision.group_id].append(decision)
            for group in batch:
                tally.add(group, stored.get(group.id, {}), new[group.id])
            stage.advance(len(batch))
    return RulePreview(
        kind.value,
        summary.groups,
        tally.changed,
        tally.other,
        tally.unsuggested,
        tally.yours,
        _examples(db, tally),
    )


def _examples(db: Database, tally: _Tally) -> tuple[RuleExample, ...]:
    ids = {i for _, now, then in tally.examples for i in (now, then and then.file_id) if i}
    records = FilesRepo(db).get_many(ids)

    def kept(file_id: int | None) -> KeptFile | None:
        return None if file_id is None else KeptFile(file_id, records[file_id].path)

    return tuple(
        RuleExample(
            group_id,
            kept(now),
            kept(None if then is None else then.file_id),
            "" if then is None else then.reason,
        )
        for group_id, now, then in tally.examples
    )


# --------------------------------------------------------------------------- explaining


@dataclass(frozen=True, slots=True)
class RuleEffect:
    """What one rule says about a file beside another file of its group (``compared_with``).

    ``ahead``: it prefers this file; ``reason`` is what speaks for the file it prefers, in plain
    words. ``counted`` 0..1: how much of the choice between the two it made, 0 when an earlier
    rule had settled it. ``decided``: it is why the kept file is ranked above the other.
    """

    code: str
    title: str
    ahead: bool
    reason: str
    counted: float
    decided: bool


@dataclass(frozen=True, slots=True)
class FileExplanation:
    """One file of a group: what is decided about it, why, and what the rules say.

    ``decision``, ``decided_by`` and ``reason`` are as stored (None and empty before anything
    was suggested), so ``reason`` also says why a file stays undecided or is kept anyway.
    ``keeper``: the file the others are compared with; it is itself compared with the best file
    that could go. ``rules`` holds every rule that tells the two apart, in the order they apply;
    it is empty for a file that is not available, and where nothing is ever suggested.
    ``outdated``: a new suggestion would differ, as the rules, the files or the user's decisions
    changed since.
    """

    file_id: int
    path: Path
    decision: str | None
    decided_by: str | None
    reason: str
    keeper: bool
    compared_with: int | None
    rules: tuple[RuleEffect, ...]
    outdated: bool


def explain(db: Database, group: MatchGroup, engine: KeeperEngine) -> tuple[FileExplanation, ...]:
    """Every member of a group with what the rules in ``engine`` say about it."""
    roots = {root.id: root for root in RootsRepo(db).list()}
    members = _candidates(db, group, engine, roots)
    stored = MatchesRepo(db).decisions(group.id)
    own = {i: d for i, d in stored.items() if d.source is DecisionSource.USER}
    fresh = matching.decide_group(group, members, own, engine) or []
    compared = _compared(group, members, stored, fresh, engine)
    would = {d.file_id: d.choice for d in fresh}
    found = []
    for member in members:
        decision = stored.get(member.id)
        keeper, other, rules = compared.get(member.id, (False, None, ()))
        old = decision is not None and member.id not in own
        found.append(
            FileExplanation(
                member.id,
                member.record.path,
                None if decision is None else decision.choice.value,
                None if decision is None else decision.source.value,
                "" if decision is None else decision.reason,
                keeper,
                other,
                rules,
                old and would.get(member.id, stored[member.id].choice) != stored[member.id].choice,
            )
        )
    return tuple(found)


def _candidates(
    db: Database, group: MatchGroup, engine: KeeperEngine, roots: Mapping[int, Root]
) -> list[Candidate]:
    ids = [member.file_id for member in group.members]
    records = FilesRepo(db).get_many(ids)
    metadata = MetadataRepo(db).get_many(ids)
    features: dict[int, dict[str, bytes]] = {i: {} for i in ids}
    for name, version in engine.features.items():
        for file_id, value in FeaturesRepo(db).get_many(ids, name, version).items():
            features[file_id][name] = value
    return [
        Candidate(records[i], metadata.get(i), roots[records[i].root_id], features[i])
        for i in ids
        if i in records and records[i].root_id in roots
    ]


_Compared = tuple[bool, int | None, tuple[RuleEffect, ...]]


def _compared(
    group: MatchGroup,
    members: list[Candidate],
    stored: Mapping[int, Decision],
    fresh: Sequence[Decision],
    engine: KeeperEngine,
) -> dict[int, _Compared]:
    """Each available file: whether it is the keeper, whom it is compared with, and the rules."""
    if not fresh or group.kind is MatchKind.AUDIO_TAGS:
        return {}  # nothing is, or can be, suggested here
    available = [c for c in members if matching.is_available(c)]
    ranking = engine.rank(available)
    keeper = _stored_keeper(ranking, stored, fresh[0].file_id)
    roles = matching.Roles.of(group)
    may_go = {c.id for c in available if not c.root.read_only and roles.may_go(c.id)}
    rival = engine.choose(available, eligible={keeper}, against=may_go).rival_id
    place = {ranked.file_id: n for n, ranked in enumerate(ranking)}
    if rival is None:  # kept although every other file ranks above it
        rival = next((i for i in place if i != keeper), None)
    found: dict[int, _Compared] = {}
    for ranked in ranking:
        other = rival if ranked.file_id == keeper else keeper
        if other is None:
            found[ranked.file_id] = (True, None, ())
            continue
        won = place[keeper] < max(place[ranked.file_id], place[other])
        leads = engine.compare(ranked, ranking[place[other]])
        found[ranked.file_id] = (
            ranked.file_id == keeper,
            other,
            tuple(_effect(lead, won) for lead in leads),
        )
    return found


def _stored_keeper(ranking: Sequence[Ranked], stored: Mapping[int, Decision], fresh: int) -> int:
    """The file the stored suggestion keeps: the one the rules choose now if it is kept, or else,
    when they changed since, the best of those that are."""
    kept = [
        ranked.file_id
        for ranked in ranking
        if ranked.file_id in stored and stored[ranked.file_id].choice is Choice.KEEP
    ]
    return fresh if fresh in kept or not kept else kept[0]


def _effect(lead: RuleLead, won: bool) -> RuleEffect:
    """``won``: the rules themselves rank the keeper above the other file. If not, it is kept for
    another reason (the user's decision, its sound), and no rule decided."""
    words = RULE_TEXTS.get(lead.name)
    title = lead.name if words is None else words.title
    return RuleEffect(lead.name, title, lead.ahead, lead.reason, lead.counted, lead.decided and won)
