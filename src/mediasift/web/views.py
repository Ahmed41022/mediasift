"""Groups, files and counts as the plain values a phone gets.

What is not named here is not sent: in particular no whole path, no place, no camera and no
date but that of the file.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from datetime import UTC
from pathlib import Path
from typing import Any

from mediasift.api import AUDIO_KINDS, KINDS, GroupInfo, Library, MemberInfo
from mediasift.core.paths import display_path

Reason = Callable[[MemberInfo], str]
Note = Callable[[str, MemberInfo], str]
"""How a member of a group of this kind matched, in the language in use."""

TEXT_LENGTH = 300
"""Characters of a tag that are sent. A damaged file can hold megabytes of "title"."""


def root_paths(library: Library) -> dict[int, Path]:
    return {root.id: root.path for root in library.list_roots()}


def state_view(library: Library) -> dict[str, Any]:
    """The counts of every kind of group."""
    return {"kinds": [_kind_view(library, kind) for kind in KINDS]}


def _kind_view(library: Library, kind: str) -> dict[str, Any]:
    found, decided = library.count_groups(kind), library.decision_tally(kind)
    return {
        "kind": kind,
        "groups": found.groups,
        "reclaimable": found.reclaimable_bytes,
        "gone": found.gone,
        "decided": decided.groups,
        "remove_files": decided.files,
        "remove_bytes": decided.bytes,
    }


def group_view(
    group: GroupInfo,
    roots: Mapping[int, Path],
    reason: Reason,
    note: Note,
    *,
    first: int = 0,
    count: int,
    undo: bool,
) -> dict[str, Any]:
    """A group with ``count`` of its files from ``first`` on.

    Files come in the order of the window: the stored one, and in groups of sounds the file the
    others were compared with comes first.
    """
    members = list(group.members)
    if group.kind in AUDIO_KINDS:
        members.sort(key=lambda member: not member.centre)
    return {
        "id": group.id,
        "kind": group.kind,
        "reclaimable": group.reclaimable_bytes,
        "count": len(members),
        "from": first,
        "undo": undo,
        "members": [
            {**_member_view(m, roots), "reason": reason(m), "note": note(group.kind, m)}
            for m in members[first : first + count]
        ],
    }


def _member_view(member: MemberInfo, roots: Mapping[int, Path]) -> dict[str, Any]:
    return {
        "id": member.file_id,
        "name": display_path(member.path.name),
        "folder": folder_text(member.path, roots.get(member.root_id)),
        "type": member.media_type,
        "size": member.size,
        "modified": member.mtime.astimezone(UTC).isoformat(timespec="seconds"),
        "width": member.width,
        "height": member.height,
        "duration": _number(member.duration),
        "fps": _number(member.fps),
        "bitrate": member.bitrate,
        "codec": _text(member.video_codec or member.audio_codec),
        "artist": _text(member.artist),
        "album": _text(member.album),
        "title": _text(member.title),
        "track": _text(member.track),
        "lossless": member.lossless,
        "decision": member.decision,
        "by": member.decided_by,
        "centre": member.centre,
        "same_as": member.hardlink_of,
        "by_sound": member.by_sound,
        "clip": None if member.clip_range is None else [_number(t) for t in member.clip_range],
    }


def folder_text(path: Path, root: Path | None) -> str:
    """The name of the library folder and what is below it, never what is above it."""
    folder = path.parent
    if root is None or not folder.is_relative_to(root):
        return display_path(folder.name)
    name = root.name or root.anchor.strip("\\/") or "/"
    return "/".join(display_path(part) for part in (name, *folder.relative_to(root).parts))


def _text(value: str | None) -> str | None:
    return None if value is None else value[:TEXT_LENGTH]


def _number(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None
