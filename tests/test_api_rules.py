"""Editable keeper rules through the facade: showing, setting, trying and explaining them.

Most tests use a library of random groups of every kind that exists only in the database, with
the metadata and features the rules read (``tests.keeper.random_groups``), so nothing is decoded.
"""

from __future__ import annotations

import random
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from mediasift.api import (
    AUDIO_TAGS,
    BURST,
    EXACT,
    KINDS,
    SIMILAR,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    CancelToken,
    ConfigError,
    GroupInfo,
    JobCancelled,
    JobContext,
    Library,
    LibraryError,
    Progress,
    RuleChanges,
)
from mediasift.core.config import KeeperSettings, Settings
from mediasift.core.types import Choice, DecisionSource, MatchGroup, MatchKind, MatchMember
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo
from mediasift.hashing.sound_quality import FEATURE_SOUND, SOUND_VERSION
from mediasift.keeper.engine import Candidate
from mediasift.keeper.image_rules import QUALITY_VERSIONS
from mediasift.keeper.video_rules import DETAIL_VERSION, FEATURE_DETAIL
from tests.keeper.random_groups import ROOTS, random_group
from tests.media.images import save_jpeg, scene
from tests.media.tree import build_tree

EDITABLE = tuple(kind for kind in KINDS if kind not in (VIDEO_CLIP, AUDIO_TAGS))
VERSIONS = {**QUALITY_VERSIONS, FEATURE_DETAIL: DETAIL_VERSION, FEATURE_SOUND: SOUND_VERSION}
GROUPS = 60
ARABIC = "صور العائلة"

CHANGES: Mapping[str, RuleChanges] = {
    EXACT: RuleChanges({"name": "off", "oldest": "high"}, {ARABIC: "prefer"}),
    SIMILAR: RuleChanges({"resolution": "off", "name": "high"}, folders_first=True),
    BURST: RuleChanges({"sharpness": "high", "resolution": "low"}, folders_first=True),
    SIMILAR_VIDEO: RuleChanges({"bitrate": "first", "sound_track": "off"}, folders_first=True),
    SIMILAR_AUDIO: RuleChanges({"lossless": "off", "sound_tags": "first"}),
    "voice_note": RuleChanges({"name": "off", "avoid_folder": "off"}, {ARABIC: "avoid"}),
}


# --------------------------------------------------------------------------- a random library


def fill(library: Library, folder: Path, kind: str, *, seed: int = 1, users: bool = True) -> None:
    """Store ``GROUPS`` random groups of ``kind``; in some, the user decided about a file."""
    db, rng = library._db, random.Random(seed)
    roots = {
        root.id: RootsRepo(db).find(folder / root.path.name)
        or RootsRepo(db).add(
            _made(folder / root.path.name), read_only=root.read_only, prefer_rank=root.prefer_rank
        )
        for root in ROOTS
    }
    planted: list[list[tuple[Candidate, FoundFile]]] = []
    for number in range(GROUPS):
        # A folder for each file keeps the paths apart; "m3" says nothing to any rule.
        planted.append(
            [
                (
                    member,
                    FoundFile(
                        roots[member.root.id].id,  # type: ignore[union-attr]
                        f"{kind}{number}/m{member.id}/{member.record.rel_path.as_posix()}",
                        member.record.media_type,
                        member.record.signature,
                    ),
                )
                for member in random_group(MatchKind(kind), rng)
            ]
        )
    FilesRepo(db).upsert_many([f for group in planted for _, f in group], ScansRepo(db).start())
    ids = {(r.root_id, r.rel_path.as_posix()): r.id for r in FilesRepo(db).iter_present()}
    known = [[(ids[f.root_id, str(f.rel_path)], c) for c, f in group] for group in planted]
    _store_facts(library, [pair for group in known for pair in group])
    MatchesRepo(db).replace_run(
        MatchKind(kind),
        [MatchGroup(MatchKind(kind), _members(kind, group, rng)) for group in known],
        matcher="test",
        matcher_version=1,
    )
    if users:
        choices = (Choice.KEEP, Choice.KEEP, Choice.REMOVE, Choice.UNDECIDED)
        MatchesRepo(db).set_decisions(
            Decision(group.id, member.file_id, rng.choice(choices), DecisionSource.USER, "mine")
            for group in list(MatchesRepo(db).iter_groups(MatchKind(kind)))[::4]
            for member in rng.sample(group.members, rng.randint(1, len(group.members)))
        )


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _store_facts(library: Library, files: list[tuple[int, Candidate]]) -> None:
    signed = [(i, c, c.record.signature) for i, c in files]
    MetadataRepo(library._db).put_many(
        MetadataValue(i, "test", 1, c.metadata, s.size, s.mtime_ns)
        for i, c, s in signed
        if c.metadata is not None
    )
    FeaturesRepo(library._db).put_many(
        FeatureValue(i, name, VERSIONS[name], value, s.size, s.mtime_ns)
        for i, c, s in signed
        for name, value in c.features.items()
    )


def _members(
    kind: str, group: list[tuple[int, Candidate]], rng: random.Random
) -> tuple[MatchMember, ...]:
    centre = rng.choice(group)[0]
    found = []
    for file_id, _ in group:
        evidence: dict[str, Any] = {"centre": True} if file_id == centre else {}
        if not evidence and kind == SIMILAR_VIDEO:
            evidence = {"by": rng.choice(("picture", "picture", "picture", "sound"))}
        elif not evidence and kind == VIDEO_CLIP:
            evidence = {"start": 1.0, "end": 4.0}
        elif not evidence and kind in (SIMILAR_AUDIO, "voice_note"):
            evidence = {
                "ber": rng.choice((0.0, 0.05, 0.15)),
                "coverage": rng.choice((1.0, 1.0, 0.8)),
                "centre_coverage": rng.choice((1.0, 1.0, 0.8)),
            }
        found.append(MatchMember(file_id, 0.0 if file_id == centre else 1.0, evidence))
    return tuple(found)


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Library]:
    # The random files do not exist: what would be measured in them is stored already.
    monkeypatch.setattr(Library, "_measure", lambda *_: None)
    with Library.open(tmp_path / "lib") as lib:
        yield lib


def rows(library: Library, *tables: str) -> list[list[tuple[Any, ...]]]:
    return [sorted(library._db.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables]


def everything(library: Library) -> object:
    names = [r[0] for r in library._db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    rules = library.directory / "rules.json"
    return rows(library, *sorted(names)), rules.read_bytes() if rules.exists() else None


Choices = dict[int, tuple[str | None, str | None]]


def by_group(library: Library, kind: str) -> dict[int, Choices]:
    return {
        g.id: {m.file_id: (m.decision, m.decided_by) for m in g.members}
        for g in library.iter_groups(kind)
    }


def kept(choices: Choices) -> set[int]:
    return {i for i, decided in choices.items() if decided == ("keep", "auto")}


# --------------------------------------------------------------------------- showing and setting


def test_rules_are_shown_set_and_reset(library: Library) -> None:
    before = library.keeper_rules(SIMILAR_VIDEO)
    assert not before.changed and not (library.directory / "rules.json").exists()

    info = library.set_keeper_rules(SIMILAR_VIDEO, CHANGES[SIMILAR_VIDEO])
    assert info == library.keeper_rules(SIMILAR_VIDEO)
    levels = {rule.code: rule.level for rule in info.rules}
    assert (levels["bitrate"], levels["sound_track"], levels["colour"]) == (
        "first",
        "off",
        "normal",
    )
    assert info.changed and info.folders_first

    # A second change adds to the first; "normal" goes back.
    more = library.set_keeper_rules(
        SIMILAR_VIDEO, RuleChanges({"bitrate": "normal"}, {ARABIC: "prefer"})
    )
    assert more.folders_first and more.folder_names("prefer")[-1] == ARABIC
    assert {r.code: r.level for r in more.rules}["bitrate"] == "normal"

    alone = library.set_keeper_rules(
        SIMILAR_VIDEO, RuleChanges({"colour": "off"}), from_built_in=True
    )
    assert [r.code for r in alone.rules if r.level != "normal"] == ["colour"]
    assert not alone.folders_first and ARABIC not in alone.folder_names("prefer")

    library.reset_keeper_rules(SIMILAR_VIDEO)
    assert library.keeper_rules(SIMILAR_VIDEO) == before


def test_two_rule_sets_do_not_affect_each_other(library: Library) -> None:
    before = {kind: library.keeper_rules(kind) for kind in KINDS}
    others = {kind: rules for kind, rules in before.items() if kind != SIMILAR}
    library.set_keeper_rules(SIMILAR, CHANGES[SIMILAR])
    assert {kind: library.keeper_rules(kind) for kind in others} == others
    library.set_keeper_rules(SIMILAR_AUDIO, CHANGES[SIMILAR_AUDIO])
    assert library.keeper_rules(SIMILAR).folders_first
    library.reset_keeper_rules(SIMILAR)
    assert library.keeper_rules(SIMILAR) == before[SIMILAR]
    assert library.keeper_rules(SIMILAR_AUDIO).changed


def test_a_bad_change_changes_nothing(library: Library) -> None:
    library.set_keeper_rules(EXACT, CHANGES[EXACT])
    before = everything(library)
    for changes in (
        RuleChanges({"oldest": "low", "read_only": "off"}),
        RuleChanges({"oldest": "low", "nonsense": "off"}),
        RuleChanges({"oldest": "low"}, {"": "prefer"}),
    ):
        with pytest.raises(ConfigError):
            library.set_keeper_rules(EXACT, changes)
        with pytest.raises(ConfigError):
            library.preview_keeper_rules(EXACT, changes)
    with pytest.raises(ConfigError, match="are fixed"):
        library.set_keeper_rules(VIDEO_CLIP, RuleChanges({"duration": "off"}))
    with pytest.raises(ConfigError, match="a kind of group is one of"):
        library.set_keeper_rules("nothing", RuleChanges())
    assert everything(library) == before


def test_a_library_open_for_reading_shows_rules_and_changes_none(tmp_path: Path) -> None:
    Library.open(tmp_path / "lib").close()
    with Library.open(tmp_path / "lib", write=False) as reader:
        assert reader.keeper_rules(EXACT).rules
        for action in (
            lambda: reader.set_keeper_rules(EXACT, CHANGES[EXACT]),
            reader.reset_keeper_rules,
        ):
            with pytest.raises(LibraryError, match="reading only"):
                action()


@pytest.mark.parametrize("kind", EDITABLE)
def test_folders_of_config_count_in_every_kind_until_the_rules_name_them(
    tmp_path: Path, kind: str
) -> None:
    settings = Settings(keeper=KeeperSettings(("misc",), ("DCIM",)))
    with Library.open(tmp_path / "lib", settings=settings) as lib:
        info = lib.keeper_rules(kind)
        assert {(f.name, f.place, f.source) for f in info.folders} == {
            ("misc", "prefer", "config"),
            ("DCIM", "avoid", "config"),
        }
        assert not info.changed
        info = lib.set_keeper_rules(kind, RuleChanges(folders={"dcim": "prefer"}))
        assert info.folder_names("prefer") == ("misc", "dcim") and not info.folder_names("avoid")
        assert {f.source for f in info.folders if f.name == "dcim"} == {"rules"}


@pytest.mark.parametrize(
    "text",
    [
        '{"format": 1, "kinds": {"exact": {"levels": {"na',
        '{"format": 1, "kinds": {"similar_audio": {"levels": {"from_a_plugin": "off"}}}}',
        '{"format": 1, "kinds": {"exact": {"levels": {"read_only": "off"}}}}',
        '{"format": 9}',
    ],
)
def test_a_bad_file_stops_suggesting_before_anything_happens(library: Library, text: str) -> None:
    fill(library, library.directory.parent / "media", EXACT)
    (library.directory / "rules.json").write_text(text, encoding="utf-8")
    before = everything(library)
    group = next(library.iter_groups(EXACT)).id
    for action in (
        lambda: library.suggest(EXACT),
        lambda: library.keeper_rules(EXACT),
        lambda: library.preview_keeper_rules(EXACT),
        lambda: library.set_keeper_rules(EXACT, RuleChanges({"name": "low"})),
        lambda: library.explain_group(group),
    ):
        with pytest.raises(ConfigError, match=r"rules\.json"):
            action()
    assert everything(library) == before


# --------------------------------------------------------------------------- trying


@pytest.mark.parametrize("kind", KINDS)
def test_a_preview_says_exactly_what_suggesting_then_does(library: Library, kind: str) -> None:
    fill(library, library.directory.parent / "media", kind)
    first = library.preview_keeper_rules(kind)
    assert first.groups == GROUPS and first.changed == first.other_changes == 0
    library.suggest(kind)
    again = library.preview_keeper_rules(kind)
    assert (again.changed, again.other_changes, again.unsuggested) == (0, 0, 0)

    earlier, stored = by_group(library, kind), everything(library)
    changes = CHANGES.get(kind)
    seen = library.preview_keeper_rules(kind, changes)
    assert everything(library) == stored, "a preview wrote something"

    if changes is not None:
        library.set_keeper_rules(kind, changes)
        assert by_group(library, kind) == earlier, "setting rules changed a decision"
    library.suggest(kind)
    later = by_group(library, kind)

    moved = [g for g in earlier if kept(earlier[g]) != kept(later[g])]
    assert seen.changed == len(moved)
    assert seen.other_changes == sum(earlier[g] != later[g] for g in earlier) - len(moved)
    assert (seen.changed > 0) is (changes is not None), "the changes were meant to matter"
    assert {e.group_id for e in seen.examples} <= set(moved)
    assert len(seen.examples) == min(50, len(moved))
    for example in seen.examples:
        members = {m.file_id: m for m in library.group(example.group_id).members}
        if example.now is not None:
            assert example.now.file_id in kept(earlier[example.group_id])
            assert members[example.now.file_id].decision != "keep"
            assert members[example.now.file_id].path == example.now.path
        if example.then is not None:
            assert members[example.then.file_id].decision == "keep"
            assert members[example.then.file_id].reason == example.why
    # What the user decided is as it was, and those groups were counted as theirs.
    for group_id, choices in earlier.items():
        for file_id, (choice, who) in choices.items():
            if who == "user":
                assert later[group_id][file_id] == (choice, "user")
    settled = [
        g
        for g, choices in earlier.items()
        if earlier[g] == later[g]
        and (("keep", "user") in choices.values() or {w for _, w in choices.values()} == {"user"})
    ]
    assert seen.yours == len(settled) > 0


def test_a_preview_of_the_built_in_rules_is_a_preview_of_the_reset(library: Library) -> None:
    fill(library, library.directory.parent / "media", SIMILAR_VIDEO)
    library.suggest(SIMILAR_VIDEO)
    original = by_group(library, SIMILAR_VIDEO)
    library.set_keeper_rules(SIMILAR_VIDEO, CHANGES[SIMILAR_VIDEO])
    library.suggest(SIMILAR_VIDEO)
    seen = library.preview_keeper_rules(SIMILAR_VIDEO, from_built_in=True)
    assert seen.changed > 0 and library.keeper_rules(SIMILAR_VIDEO).changed
    library.reset_keeper_rules(SIMILAR_VIDEO)
    library.suggest(SIMILAR_VIDEO)
    assert by_group(library, SIMILAR_VIDEO) == original


def test_a_preview_reports_progress_and_can_be_cancelled(library: Library) -> None:
    fill(library, library.directory.parent / "media", EXACT)
    seen: list[Progress] = []
    library.preview_keeper_rules(EXACT, CHANGES[EXACT], JobContext(on_progress=seen.append))
    assert (seen[-1].stage, seen[-1].done, seen[-1].total) == ("trying the rules", GROUPS, GROUPS)
    before, token = everything(library), CancelToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        library.preview_keeper_rules(EXACT, CHANGES[EXACT], JobContext(token))
    assert everything(library) == before


def test_a_preview_measures_like_a_suggestion_but_decides_nothing(tmp_path: Path) -> None:
    media = tmp_path / "media"
    picture = scene(3, (480, 360))
    save_jpeg(picture, _made(media / "WhatsApp Images") / "a.jpg", quality=92)
    save_jpeg(picture.resize((240, 180)), _made(media / "Camera") / "b.jpg", quality=80)
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(media)
        lib.scan()
        assert lib.find_similar("loose").groups == 1
        stages: list[Progress] = []
        seen = lib.preview_keeper_rules(SIMILAR, None, JobContext(on_progress=stages.append))
        assert "image quality" in {p.stage for p in stages}
        assert (seen.groups, seen.unsuggested, seen.changed) == (1, 1, 0)
        assert rows(lib, "decisions") == [[]]
        lib.suggest(SIMILAR)
        group = next(lib.iter_groups(SIMILAR))
        assert _keeper(group).name == "a.jpg"
        first = RuleChanges(folders_first=True)
        assert lib.preview_keeper_rules(SIMILAR, first).changed == 1
        assert _keeper(lib.group(group.id)).name == "a.jpg"
        lib.set_keeper_rules(SIMILAR, first)
        lib.suggest(SIMILAR)
        assert _keeper(lib.group(group.id)).name == "b.jpg"


def _keeper(group: GroupInfo) -> Path:
    return next(m.path for m in group.members if m.decision == "keep")


# --------------------------------------------------------------------------- explaining


@pytest.mark.parametrize("kind", KINDS)
def test_every_file_is_explained_as_it_is_stored(library: Library, kind: str) -> None:
    fill(library, library.directory.parent / "media", kind, seed=2)
    library.suggest(kind)
    before, decided = everything(library), 0
    for group in library.iter_groups(kind):
        files = library.explain_group(group.id)
        assert [(f.file_id, f.path, f.decision, f.decided_by, f.reason) for f in files] == [
            (m.file_id, m.path, m.decision, m.decided_by, m.reason) for m in group.members
        ]
        assert not any(f.outdated for f in files)
        keepers = [f for f in files if f.keeper]
        if kind == AUDIO_TAGS:
            assert not keepers and not any(f.rules for f in files)
            continue
        assert len(keepers) <= 1
        for file in files:
            if not keepers:
                assert file.compared_with is None and not file.rules
                continue
            keeper = keepers[0]
            assert file.decision == "keep" or file is not keeper
            assert file.compared_with == keeper.file_id or file is keeper
            against = [r for r in file.rules if r.decided]
            # What decided speaks for the kept file, whichever of the two is explained.
            assert all(r.ahead is file.keeper and r.counted > 0 for r in against)
            decided += bool(against)
        if keepers and keepers[0].reason.startswith("kept: ") and keepers[0].decided_by == "auto":
            said = {r.reason for r in keepers[0].rules if r.ahead}
            shown = keepers[0].reason.removeprefix("kept: ")
            fixed = ("has sound the others", "the recording the", "nothing sets")
            assert shown.startswith(fixed) or any(
                shown.startswith(reason) for reason in said if reason
            )
    assert everything(library) == before
    assert decided > GROUPS / 2 or kind == AUDIO_TAGS


def test_a_file_that_is_better_but_not_kept_is_explained_without_a_deciding_rule(
    library: Library,
) -> None:
    fill(library, library.directory.parent / "media", EXACT, users=False)
    library.suggest(EXACT)
    group = next(g for g in library.iter_groups(EXACT) if len(g.members) == 2)
    loser = next(m.file_id for m in group.members if m.decision != "keep")
    library.decide(group.id, loser, "keep")
    library.suggest(EXACT)
    files = {f.file_id: f for f in library.explain_group(group.id)}
    assert files[loser].keeper and files[loser].decided_by == "user"
    assert not any(r.decided for f in files.values() for r in f.rules)
    other = next(f for i, f in files.items() if i != loser)
    assert any(r.ahead and r.counted > 0 for r in other.rules)


def test_an_explanation_says_when_the_rules_changed_since(library: Library) -> None:
    fill(library, library.directory.parent / "media", EXACT)
    library.suggest(EXACT)
    seen = library.preview_keeper_rules(EXACT, CHANGES[EXACT])
    library.set_keeper_rules(EXACT, CHANGES[EXACT])
    example = next(e for e in seen.examples if e.now and e.then)
    files = {f.file_id: f for f in library.explain_group(example.group_id)}
    assert example.now is not None and example.then is not None
    assert files[example.now.file_id].outdated and files[example.then.file_id].outdated
    # It still explains the stored suggestion: the file kept now is the one compared with.
    assert files[example.then.file_id].compared_with == example.now.file_id
    library.suggest(EXACT)
    assert not any(f.outdated for f in library.explain_group(example.group_id))


def test_a_group_nobody_suggested_anything_for_is_explained_too(tmp_path: Path) -> None:
    tree = build_tree(tmp_path / "media")
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(tree.root)
        lib.scan()
        lib.find_exact()
        for group in lib.iter_groups(EXACT):
            files = lib.explain_group(group.id)
            assert {(f.decision, f.reason, f.outdated) for f in files} == {(None, "", False)}
            assert sum(f.keeper for f in files) == 1
        with pytest.raises(LibraryError, match="no group"):
            lib.explain_group(10**6)
