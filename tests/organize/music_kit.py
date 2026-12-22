"""A library of small stand-in sound files whose tags are written straight into the index.

Organizing by tags needs stored metadata, not sound, so the files hold a few bytes and the
rows are what the audio reader would store.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mediasift.core.types import MediaMetadata
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.organize.music import MUSIC_TEMPLATE, music_plan
from mediasift.organize.plan import OrganizePlan
from tests.actions.move_kit import LATEST, MoveWorld

FIELDS = ("artist", "album", "title", "track")


def metadata(**tags: Any) -> MediaMetadata:
    """Stored tags: the four with their own column, the others in ``extra``."""
    own = {name: tags.pop(name) for name in FIELDS if name in tags}
    return MediaMetadata(**own, extra=tags)


class MusicWorld(MoveWorld):
    """``MoveWorld`` with tagged songs and the music plan."""

    def songs(self, songs: Mapping[str, Mapping[str, Any] | None], root: str = "photos") -> None:
        """Write and index songs by path with their tags; None leaves the tags unread."""
        for number, rel in enumerate(songs):
            self.write(rel, f"{root} sound {number}".encode(), root)
        self.scan()
        values = []
        for rel, tags in songs.items():
            if tags is not None:
                record = self.record(rel, root)
                sig = record.signature
                found = metadata(**tags)
                values.append(MetadataValue(record.id, "t", 1, found, sig.size, sig.mtime_ns))
        MetadataRepo(self.db).put_many(values)

    def music_plan(self, template: str = MUSIC_TEMPLATE, **options: Any) -> OrganizePlan:
        options.setdefault("not_after", LATEST)
        return music_plan(self.db, options.pop("target", self.target()), template, **options)

    def places(self, plan: OrganizePlan) -> dict[str, str]:
        """Where each planned file goes, both paths relative."""
        return {
            p.file.rel_path.as_posix(): p.destination.relative_to(self.target()).as_posix()
            for p in plan.files
        }


def folders(paths: Mapping[str, str]) -> set[str]:
    return {Path(place).parent.as_posix() for place in paths.values()}
