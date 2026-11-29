"""The manifest: readable without the database, consistent with it, minimal."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift.actions import fsops
from mediasift.actions.manifest import (
    MANIFEST_NAME,
    ManifestEntry,
    append,
    latest_events,
    read_manifest,
)
from mediasift.core import paths
from mediasift.core.paths import QUARANTINE_FOLDER
from mediasift.core.types import FileSignature
from mediasift.db.oplog import OpState
from tests.actions.test_plan_world import World

KEYS = {
    "v",
    "event",
    "session",
    "session_id",
    "op",
    "seq",
    "action",
    "backend",
    "src",
    "dst",
    "size",
    "mtime_ns",
    "dev",
    "inode",
    "full_hash",
    "keeper",
    "time",
    "extra",
}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.close()


def applied(world: World, rels: list[str]) -> int:
    for rel in rels:
        world.write(rel, b"same content")
    world.index()
    world.keep_first(*rels)
    report = world.apply()
    assert report.session_id is not None
    return report.session_id


def manifests(world: World) -> list[Path]:
    return sorted((world.root().path / QUARANTINE_FOLDER).rglob(MANIFEST_NAME))


def test_manifest_is_consistent_with_the_operations_table(world: World) -> None:
    rels = ["keep.jpg", "a/copy1.jpg", "a/copy2.jpg", "صورة.jpg"]
    for rel in rels:
        world.write(rel, b"same content")
    world.index()
    world.keep_first(*rels)
    plan = world.plan()
    world.write("a/copy2.jpg", b"SAME CONTENT")  # skipped: no manifest event
    report = world.apply(plan)
    assert report.session_id is not None
    [path] = manifests(world)
    entries = read_manifest(path)
    ops = {op.id: op for op in world.operations(report.session_id)}
    moved = {op_id for op_id, op in ops.items() if op.state is OpState.DONE}
    assert len(moved) == 2
    assert [e.event for e in entries] == ["pending", "done"] * 2
    for op_id, entry in latest_events(entries).items():
        op = ops[op_id]
        assert op_id in moved and entry.event == op.state.value
        assert (entry.src, entry.dst, entry.full_hash) == (op.src, op.dst, op.full_hash)
        assert entry.keeper == op.keeper_path
        assert op.signature is not None
        assert (entry.size, entry.mtime_ns) == (op.signature.size, op.signature.mtime_ns)
        assert entry.session == op.detail["session"] and entry.seq == op.seq
    assert path.parent.name == ops[min(moved)].detail["session"]


def test_manifest_alone_is_enough_to_restore(world: World) -> None:
    rels = ["keep.jpg", "a/copy1.jpg", "a/b/copy2.jpg"]
    applied(world, rels)
    world.close()
    for path in manifests(world):
        for entry in latest_events(read_manifest(path)).values():
            assert entry.event == "done" and entry.dst is not None
            assert entry.full_hash is not None and entry.size is not None
            assert fsops.hash_file(entry.dst) == entry.full_hash
            signature = paths.signature(entry.dst)
            fsops.move_no_replace(entry.dst, entry.src, signature)
    world.reopen()
    assert all(world.path(rel).read_bytes() == b"same content" for rel in rels)


def test_manifest_holds_only_paths_hashes_sizes_and_times(world: World) -> None:
    applied(world, ["keep.jpg", "copy.jpg"])
    [path] = manifests(world)
    lines = path.read_text(encoding="ascii").splitlines()
    assert lines
    for line in lines:
        data = json.loads(line)
        assert set(data) == KEYS
        assert data["extra"] == {}


def test_undo_adds_its_events_to_the_manifest(world: World) -> None:
    applied(world, ["keep.jpg", "copy.jpg"])
    world.undo()
    [path] = manifests(world)
    events = [(e.action, e.event) for e in read_manifest(path)]
    assert events == [
        ("remove", "pending"),
        ("remove", "done"),
        ("restore", "pending"),
        ("restore", "done"),
        ("remove", "undone"),
    ]


def test_a_folder_named_like_the_manifest_does_not_collide(world: World) -> None:
    applied(world, ["keep.jpg", f"{MANIFEST_NAME}/copy.jpg"])
    [path] = manifests(world)
    [entry] = [e for e in read_manifest(path) if e.event == "done"]
    assert entry.dst is not None and entry.dst.parent.name == "manifest (2).jsonl"
    assert path.is_file()


def entry(**changes: object) -> ManifestEntry:
    values: dict[str, object] = {
        "event": "pending",
        "session": "s1",
        "session_id": 1,
        "operation_id": 7,
        "seq": 1,
        "action": "remove",
        "backend": "quarantine",
        "src": Path("/photos/صورة العائلة.jpg"),
        "dst": Path("/photos/.mediasift-quarantine/s1/صورة العائلة.jpg"),
        "size": 5,
        "mtime_ns": 10**18,
        "dev": 2**63 + 5,
        "inode": 2**64 - 1,
        "full_hash": bytes(range(32)),
        "keeper": Path("/photos/keep.jpg"),
        "time": "2026-01-01T00:00:00.000+00:00",
        "extra": {"guard": "/photos/.mediasift-quarantine/s1/g.jpg"},
    }
    values.update(changes)
    return ManifestEntry(**values)  # type: ignore[arg-type]


def test_entries_round_trip_including_unusual_names(tmp_path: Path) -> None:
    path = tmp_path / MANIFEST_NAME
    odd = Path(tmp_path / "bad\udcff name.jpg")  # an undecodable Linux name
    written = [entry(), entry(event="done", src=odd, dst=None, full_hash=None, keeper=None)]
    for item in written:
        append(path, item)
    assert read_manifest(path) == written
    assert path.read_bytes().isascii()


def test_a_torn_last_line_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / MANIFEST_NAME
    append(path, entry())
    with open(path, "ab") as file:
        file.write(b'{"v": 1, "event": "do')
    assert read_manifest(path) == [entry()]


def test_foreign_and_broken_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / MANIFEST_NAME
    path.write_bytes(b'{"v": 99}\n[1, 2]\nnot json\n{"v": 1, "event": "x"}\n\n')
    append(path, entry())
    assert read_manifest(path) == [entry()]


def test_signature_fields_survive_large_identities(tmp_path: Path) -> None:
    path = tmp_path / MANIFEST_NAME
    append(path, entry())
    [read] = read_manifest(path)
    signature = FileSignature(read.size or 0, read.mtime_ns or 0, read.dev or 0, read.inode or 0)
    assert (signature.dev, signature.inode) == (2**63 + 5, 2**64 - 1)
