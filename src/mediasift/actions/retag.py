"""Fix tags of sound files: a corrected copy takes a file's place, logged first, undoable.

**The original is never written to.** For every edit, as late as possible:

1. The checks of phase 2 that need no keeper: the file is unchanged since the scan, regular,
   not read-only, has one name only (a hard link would keep the old tags), and lies in its
   enabled, writable root and not in a quarantine.
2. ffmpeg writes a copy with the new tags under a temporary name of MediaSift's own in the same
   folder. Nothing is encoded again. The copy gets the original's times and permissions and is
   flushed to disk.
3. The copy is proven faithful, or refused. ffmpeg silently drops what it does not know, so
   besides asking ffprobe, both files are taken apart here (``_look_inside``): every ID3 frame,
   Vorbis comment, FLAC block and MP4 item other than the changed ones must be in both, with
   the same content. The encoded sound, the covers, the chapters and the length must be equal
   too, and the new tags must read back exactly as asked. Any difference removes the temporary
   copy and refuses the edit; nothing else was touched.
4. A ``retag`` is committed as ``pending``, with both places, both hashes and the temporary name.
5. The original is renamed into the quarantine, then the copy into its place, neither replacing
   anything. When the second move fails, the original goes back at once.
6. ``done`` is committed together with the index row: it keeps its id, and only the sound
   fingerprint of the old content stays valid, because the sound is proven to be the same.

What a tagged copy does not keep, on purpose: the name of the program that wrote the file
(``encoder``, the vendor of Vorbis comments) and its notes about itself in the first frame of
an MP3 (settings, measured volume), padding, and a FLAC seek table. An old ID3v1 tag
is written again when its text is plain ASCII, and left out otherwise, but only after checking
that it says nothing the ID3v2 tag does not say. Windows gives the copy a creation time and
access rights of its own, as any new file in the folder. Undo brings the original back with all
of it.

Undo (``prepare_undo``) and recovery (``swap_state``) see the same pair of moves, a ``Swap``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import struct
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, BinaryIO

from mediasift.actions import checks, fsops, manifest
from mediasift.actions.backends import QuarantineBackend, base
from mediasift.actions.backends.base import PlannedRemoval, RestoreRequest, StoredFile
from mediasift.actions.backends.quarantine import make_quarantine_folder
from mediasift.actions.move import expect_recorded
from mediasift.actions.oplog import (
    CHANGES,
    CODE,
    MANIFEST,
    PLANNED,
    ROOT_ID,
    SESSION,
    TAGGED,
    TAGGED_HASH,
    TEMP,
    WHERE,
    OperationLog,
    away_of,
    new_folder_name,
    tagged_file,
    tagged_of,
    temp_of,
)
from mediasift.core import ffmpeg, paths
from mediasift.core.errors import (
    ActionError,
    FileChanged,
    JobCancelled,
    LibraryError,
    MediaSiftError,
    ReaderError,
    SafetyError,
)
from mediasift.core.paths import QUARANTINE_FOLDER, display_path, fs_path
from mediasift.core.types import FileRecord, FileSignature, FileStatus, MediaMetadata, Root
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    Operation,
    OpSession,
    OpState,
    SessionKind,
    SessionState,
)
from mediasift.db.roots import RootsRepo
from mediasift.hashing.audio_fp import FEATURE_AFP
from mediasift.hashing.exact import FEATURE_FULL, FULL_VERSION
from mediasift.jobs.context import JobContext
from mediasift.readers.audio import TAG_KEYS, AudioReader, metadata_from_probe, read_tags

log = logging.getLogger(__name__)

STAGE = "fixing tags"
RETAG = "retag"
"""Backend name of a tag fix, and of the restore that undoes one."""

FIELDS = ("artist", "album", "title", "track", "album_artist", "disc", "genre", "date")
"""The tags that can be changed, under the names of ``MediaMetadata``."""

FORMATS: Mapping[str, str] = MappingProxyType(
    {
        ".mp3": "mp3",
        ".flac": "flac",
        ".m4a": "mp4",
        ".m4b": "mp4",
        ".ogg": "ogg",
        ".opus": "ogg",
    }
)
"""Extensions whose tags can be changed, and their container. Everything else is refused."""

DISK_FULL = "disk_full"
"""Code of the edit that found the disk full; the session stops after it."""

MAX_TEXT = 1000
"""Longest tag text. A name is far shorter, and a command line on Windows is limited."""

MAKING = "making"
"""In the summary of a running session: the temporary copy being made, before it is logged."""

_SPARE_ROOM = 4 * 1024 * 1024
"""Room asked for beyond the size of the original: longer tags, and the log."""

_PROBED = {"mp3": "mp3", "flac": "flac", "mp4": "mov", "ogg": "ogg"}
_OGG_CODECS = frozenset({"vorbis", "opus"})


# --- what a caller sees ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TagEdit:
    """New text for some tags of one file; None removes the tag. Fields: :data:`FIELDS`."""

    file_id: int
    changes: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class PlannedEdit:
    """An edit that would be tried: ``before`` is what the index has for the changed fields."""

    file: FileRecord
    changes: Mapping[str, str | None]
    before: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class RefusedEdit:
    """An edit that would not be tried, and why. ``path`` is None for an unknown file."""

    file_id: int
    path: Path | None
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class RetagPlan:
    """A dry run. Whether ffmpeg can keep everything in a file shows only when it is done."""

    edits: tuple[PlannedEdit, ...] = ()
    refused: tuple[RefusedEdit, ...] = ()


@dataclass(frozen=True, slots=True)
class RetagResult:
    """What happened to one file. ``code`` says why a skipped file was left alone.

    ``before`` holds the old text of the changed fields, read from the file. ``where`` is
    where a file that needs attention is.
    """

    file_id: int
    path: Path | None
    state: OpState
    operation_id: int | None = None
    changes: Mapping[str, str | None] = field(default_factory=dict)
    before: Mapping[str, str | None] = field(default_factory=dict)
    code: str | None = None
    message: str = ""
    where: Path | None = None


@dataclass(frozen=True, slots=True)
class RetagReport:
    """The outcome of a session. ``session_id`` is None when there was nothing to do.

    ``stopped`` says why the session ended before the last file (a full disk, no ffmpeg);
    ``not_reached`` files were then, or after a cancel, left as they were.
    """

    session_id: int | None
    state: SessionState
    results: tuple[RetagResult, ...] = ()
    stopped: str | None = None
    not_reached: int = 0
    problems: tuple[str, ...] = field(default_factory=tuple)

    def with_state(self, state: OpState) -> list[RetagResult]:
        return [result for result in self.results if result.state is state]

    @property
    def done(self) -> list[RetagResult]:
        return self.with_state(OpState.DONE)

    @property
    def skipped(self) -> list[RetagResult]:
        return self.with_state(OpState.SKIPPED)

    @property
    def failed(self) -> list[RetagResult]:
        return self.with_state(OpState.FAILED)

    @property
    def needs_attention(self) -> list[RetagResult]:
        return self.with_state(OpState.NEEDS_ATTENTION)


def plan_retag(db: Database, edits: Sequence[TagEdit]) -> RetagPlan:
    """The dry run: list the edits and what already speaks against them. Changes nothing."""
    roots = {root.id: root for root in RootsRepo(db).list()}
    records = FilesRepo(db).get_many(edit.file_id for edit in edits)
    stored = MetadataRepo(db).get_many(edit.file_id for edit in edits)
    planned, refused = [], []
    for edit in edits:
        record = records.get(edit.file_id)
        try:
            if record is None:
                raise _unknown(edit)
            _check(edit, record, roots)
            before = _stored_tags(stored.get(edit.file_id), edit.changes)
            if edit.file_id in stored and before == dict(edit.changes):
                raise _no_change(record.path)
        except (SafetyError, ActionError) as exc:
            code = exc.code if isinstance(exc, SafetyError) else "failed"
            path = None if record is None else record.path
            refused.append(RefusedEdit(edit.file_id, path, code, str(exc)))
        else:
            planned.append(PlannedEdit(record, dict(edit.changes), before))
    return RetagPlan(tuple(planned), tuple(refused))


def retag_files(
    db: Database,
    edits: Sequence[TagEdit],
    job: JobContext | None = None,
    *,
    summary: Mapping[str, Any] | None = None,
) -> RetagReport:
    """Carry out exactly these edits. Refuses a library opened for reading.

    Raises ``ReaderError`` (``unavailable``) without ffmpeg, before anything is done.
    """
    if not db.writable:
        raise LibraryError("the library is open for reading only; no tags were changed")
    if not edits:
        return RetagReport(None, SessionState.DONE)
    if not ffmpeg.available():
        problem = ffmpeg.tools().problem or "ffmpeg was not found"
        raise ReaderError(f"tags cannot be changed: {problem}", kind="unavailable")
    return _Run(db, edits, job or JobContext(), summary or {}).run()


# --- checks before anything is read ---------------------------------------------------


def _check(edit: TagEdit, record: FileRecord, roots: dict[int, Root]) -> tuple[Root, FileSignature]:
    """Everything that can be told without reading the content."""
    _check_changes(edit.changes)
    if record.path.suffix.lower() not in FORMATS:
        raise SafetyError(
            f"the tags of {display_path(record.path)} cannot be changed: only mp3, flac, m4a, "
            "m4b, ogg and opus files are supported",
            code="unsupported",
        )
    root, current = checks.check_location(record, roots)
    expect_recorded(record, current)
    if current.nlink != 1:
        raise SafetyError(
            f"{display_path(record.path)} has another name (a hard link), which would keep "
            "the old tags",
            code="hard_link",
        )
    QuarantineBackend().check(record.path, root)
    return root, current


def _check_changes(changes: Mapping[str, str | None]) -> None:
    if not changes:
        raise SafetyError("no tag was named to change", code="no_change")
    for name, text in changes.items():
        if name not in FIELDS:
            raise SafetyError(f"{name!r} is not a tag that can be changed", code="bad_text")
        if text is None:
            continue
        # Readers trim tags and drop control characters: such text would not read back.
        unusable = any(unicodedata.category(char) in ("Cc", "Cs") for char in text)
        if unusable or not text or text != text.strip() or len(text) > MAX_TEXT:
            raise SafetyError(
                f"the new {name} is empty, too long, or has control characters or spaces around it",
                code="bad_text",
            )


def _unknown(edit: TagEdit) -> SafetyError:
    return SafetyError(f"there is no file with number {edit.file_id}", code="unknown_file")


def _no_change(path: Path) -> SafetyError:
    return SafetyError(f"{display_path(path)} has these tags already", code="no_change")


def _stored_tags(
    metadata: MediaMetadata | None, names: Mapping[str, object]
) -> dict[str, str | None]:
    if metadata is None:
        return dict.fromkeys(names)
    own = {"artist": metadata.artist, "album": metadata.album}
    own |= {"title": metadata.title, "track": metadata.track}
    return {name: own[name] if name in own else metadata.extra.get(name) for name in names}


# --- the session ----------------------------------------------------------------------


class _Stop(Exception):
    """Every later file would fail like this one: stop the session."""


@dataclass(frozen=True, slots=True)
class _Ready:
    """A verified copy waiting beside the original, and everything its log entry needs."""

    root: Root
    original: FileSignature
    original_hash: bytes
    temp: Path
    tagged: FileSignature
    tagged_hash: bytes
    metadata: MediaMetadata
    before: Mapping[str, str | None]


class _Run:
    def __init__(
        self,
        db: Database,
        edits: Sequence[TagEdit],
        job: JobContext,
        summary: Mapping[str, Any],
    ) -> None:
        self._db = db
        self._edits = edits
        self._job = job
        self._log = OperationLog(db)
        self._roots = {root.id: root for root in RootsRepo(db).list()}
        self._manifests: dict[int, Path] = {}
        self._results: list[RetagResult] = []
        session = self._log.repo.create_session(
            SessionKind.RETAG, summary={**summary, "items": len(edits)}
        )
        self._session_id = session.id
        self._folder = new_folder_name(session.id)
        self._note({"folder": self._folder})

    def _note(self, summary: Mapping[str, Any]) -> None:
        self._log.repo.set_session_state(self._session_id, SessionState.RUNNING, summary=summary)

    def run(self) -> RetagReport:
        cancelled, stopped = False, None
        with self._job.stage(STAGE, len(self._edits)) as stage:
            for edit in self._edits:
                if self._job.cancelled:
                    cancelled = True
                    break
                try:
                    self._one(edit)
                except JobCancelled:
                    cancelled = True
                    break
                except _Stop as stop:
                    stopped = str(stop)
                    break
                shown = self._results[-1].path
                stage.advance(current="" if shown is None else display_path(shown))
        state = self._final_state(cancelled, stopped)
        counts = {s.value: len([r for r in self._results if r.state is s]) for s in OpState}
        self._log.repo.set_session_state(
            self._session_id, state, summary={"counts": counts, "stopped": stopped, MAKING: None}
        )
        return RetagReport(
            self._session_id,
            state,
            tuple(self._results),
            stopped,
            len(self._edits) - len(self._results),
            tuple(self._log.problems),
        )

    def _final_state(self, cancelled: bool, stopped: str | None) -> SessionState:
        if cancelled:
            return SessionState.CANCELLED
        states = {result.state for result in self._results}
        if OpState.DONE in states:
            return SessionState.PARTIAL if stopped or states - {OpState.DONE} else SessionState.DONE
        return SessionState.FAILED

    def _is_cancelled(self) -> bool:
        return self._job.cancelled

    # --- one file ---

    def _one(self, edit: TagEdit) -> None:
        record = FilesRepo(self._db).get_many([edit.file_id]).get(edit.file_id)
        if record is None:
            exc = _unknown(edit)
            self._results.append(
                RetagResult(edit.file_id, None, OpState.SKIPPED, code=exc.code, message=str(exc))
            )
            return
        try:
            ready = self._prepare(edit, record)
        except SafetyError as exc:
            self._refused(edit, record, OpState.SKIPPED, exc.code, str(exc))
        except fsops.DiskFull as exc:
            self._refused(edit, record, OpState.FAILED, DISK_FULL, str(exc))
            raise _Stop(f"the disk is full: {exc}") from exc
        except ActionError as exc:
            self._refused(edit, record, OpState.FAILED, None, str(exc))
        except ReaderError as exc:
            self._refused(edit, record, OpState.FAILED, exc.kind, str(exc))
            raise _Stop(str(exc)) from exc
        else:
            self._put_in_place(edit, record, ready)

    def _prepare(self, edit: TagEdit, record: FileRecord) -> _Ready:
        """Make the copy and prove it. Whatever fails leaves the folder as it was."""
        path = record.path
        root, current = _check(edit, record, self._roots)
        container = FORMATS[path.suffix.lower()]
        before = _look(path, container, self._is_cancelled)
        _expect_suitable(path, before)
        keys = {name: _key_in_use(before, name) for name in edit.changes}
        old = {name: _tag(before, key) for name, key in keys.items()}
        if old == dict(edit.changes):
            raise _no_change(path)
        digest = self._hash(path, current)
        _expect_room(path, current.size)
        temp = path.parent / fsops.temp_name()
        self._note({MAKING: str(temp)})  # so that recovery finds what a crash leaves half made
        made = _create_empty(temp)
        try:
            self._write(path, temp, before, {keys[n]: text for n, text in edit.changes.items()})
            _finish_copy(path, temp)
            after = _look(temp, container, self._is_cancelled, copy_of=path)
            _expect_faithful(path, before, after, keys, edit.changes)
            tagged_hash, tagged = _hash(temp, self._is_cancelled)
            if not tagged.same_file(made) or tagged.mtime_ns != current.mtime_ns:
                raise SafetyError(
                    f"the copy of {display_path(path)} is not the file that was made, or its "
                    "time could not be kept",
                    code="not_faithful",
                )
            metadata = metadata_from_probe(after.probe)
        except Exception:
            self._drop(temp, made)
            raise
        return _Ready(root, current, digest, temp, tagged, tagged_hash, metadata, old)

    def _hash(self, path: Path, current: FileSignature) -> bytes:
        digest, hashed = _hash(path, self._is_cancelled)
        if not fsops.unchanged(hashed, current):
            raise SafetyError(f"{display_path(path)} has changed", code="changed")
        return digest

    def _write(self, path: Path, temp: Path, before: _Look, tags: Mapping[str, str | None]) -> None:
        inside = before.inside
        options = ffmpeg.TagOptions(
            id3_version=inside.id3_version or 3,
            id3v1=inside.id3v1 is not None and _is_plain(before.probe, tags),
            vbr_header=inside.vbr_header,
            brand=inside.brand,
        )
        # ffmpeg leaves out the encoder's name; given under its own ID3 name it stays.
        kept = {
            name: text
            for name, text in inside.facts
            if name == "TSSE" and "\0" not in text and len(text) <= MAX_TEXT
        }
        try:
            ffmpeg.write_tagged_copy(
                path,
                temp,
                inside.container,
                {**kept, **tags},
                options,
                cancelled=self._is_cancelled,
            )
        except ReaderError as exc:
            if exc.kind == "unavailable":
                raise
            if exc.kind == "disk_full":
                raise fsops.DiskFull(str(exc)) from exc
            raise SafetyError(
                f"a copy of {display_path(path)} with new tags cannot be written: {exc}",
                code="unsupported",
            ) from exc

    def _drop(self, temp: Path, made: FileSignature) -> None:
        """Remove our own copy, or report it: never leave it silently."""
        try:
            _drop_temp(temp, made)
        except MediaSiftError as exc:
            self._leftover(temp, exc)

    def _leftover(self, temp: Path, why: object) -> None:
        self._log.problems.append(
            f"a temporary copy was left at {display_path(temp)}; it may be deleted ({why})"
        )

    # --- the two moves ---

    def _put_in_place(self, edit: TagEdit, record: FileRecord, ready: _Ready) -> None:
        path = record.path
        try:
            manifest_path = self._manifest(ready.root)
            planned = QuarantineBackend().plan_destination(path, ready.root, self._folder)
            make_quarantine_folder(planned)
        except MediaSiftError as exc:
            self._drop(ready.temp, ready.tagged)
            code = exc.code if isinstance(exc, SafetyError) else None
            self._refused(edit, record, OpState.FAILED, code, str(exc))
            return
        new = self._operation(edit, record, ready, planned.dst, manifest_path)
        try:
            op = self._log.log_pending(self._session_id, new)
        except ActionError as exc:  # logged as failed already
            self._drop(ready.temp, ready.tagged)
            self._add(edit, record, None, OpState.FAILED, message=str(exc))
            return
        swap = Swap(
            place=path,
            away=planned.dst,
            source=ready.temp,
            outgoing=ready.original,
            outgoing_hash=ready.original_hash,
            incoming=ready.tagged,
            incoming_hash=ready.tagged_hash,
        )
        try:
            placed = carry_out(swap)
        except MediaSiftError as exc:
            self._failure(edit, record, ready, op, exc)
            return
        self._log.settle(
            op,
            OpState.DONE,
            also=lambda: index_new_content(
                self._db, record.id, path, placed, ready.tagged_hash, ready.metadata
            ),
        )
        self._add(edit, record, op.id, OpState.DONE, before=ready.before)

    def _manifest(self, root: Root) -> Path:
        path = self._manifests.get(root.id)
        if path is None:
            path = self._manifests[root.id] = manifest.prepare(root, self._folder)
        return path

    def _operation(
        self, edit: TagEdit, record: FileRecord, ready: _Ready, dst: Path, manifest_path: Path
    ) -> NewOperation:
        return NewOperation(
            action=OpAction.RETAG,
            backend=RETAG,
            src=record.path,
            dst=dst,
            file_id=record.id,
            signature=ready.original,
            full_hash=ready.original_hash,
            detail={
                ROOT_ID: ready.root.id,
                SESSION: self._folder,
                MANIFEST: str(manifest_path),
                PLANNED: {TEMP: str(ready.temp), TAGGED_HASH: ready.tagged_hash.hex()},
                TAGGED: tagged_file(ready.tagged),
                CHANGES: {name: [ready.before[name], new] for name, new in edit.changes.items()},
            },
        )

    # --- logging ---

    def _failure(
        self,
        edit: TagEdit,
        record: FileRecord,
        ready: _Ready,
        op: Operation,
        exc: MediaSiftError,
    ) -> None:
        """Settle an edit whose copy did not reach the file's place."""
        if isinstance(exc, fsops.MisplacedFile):
            # The copy stays: with the original away, it may be the only file in the folder.
            if fsops.stat_or_none(ready.temp) is not None:
                self._log.problems.append(
                    f"the copy with the new tags is at {display_path(ready.temp)}"
                )
            state, detail = OpState.NEEDS_ATTENTION, {WHERE: str(exc.path)}
            self._log.settle(op, state, detail=detail, error=str(exc))
            self._add(edit, record, op.id, state, message=str(exc), where=exc.path)
            return
        self._drop(ready.temp, ready.tagged)
        code = exc.code if isinstance(exc, SafetyError) else None
        state = OpState.FAILED if code is None else OpState.SKIPPED
        self._log.settle(op, state, detail={CODE: code}, error=str(exc))
        self._add(edit, record, op.id, state, code=code, message=str(exc))

    def _refused(
        self,
        edit: TagEdit,
        record: FileRecord,
        state: OpState,
        code: str | None,
        message: str,
    ) -> None:
        """Log an edit that was refused before anything moved."""
        new = NewOperation(
            action=OpAction.RETAG,
            backend=RETAG,
            src=record.path,
            file_id=record.id,
            signature=record.signature,
            detail={ROOT_ID: record.root_id, CODE: code},
        )
        self._log.log_settled(self._session_id, new, state, message)
        self._add(edit, record, None, state, code=code, message=message)

    def _add(
        self,
        edit: TagEdit,
        record: FileRecord,
        op_id: int | None,
        state: OpState,
        *,
        before: Mapping[str, str | None] | None = None,
        code: str | None = None,
        message: str = "",
        where: Path | None = None,
    ) -> None:
        self._results.append(
            RetagResult(
                record.id,
                record.path,
                state,
                op_id,
                dict(edit.changes),
                dict(before or {}),
                code,
                message,
                where,
            )
        )


# --- making the copy ------------------------------------------------------------------


def _hash(path: Path, cancel: Callable[[], bool] | None) -> tuple[bytes, FileSignature]:
    try:
        return fsops.hash_with_signature(path, cancel)
    except FileChanged as exc:
        raise SafetyError(str(exc), code="changed") from exc


def _expect_room(path: Path, size: int) -> None:
    """Refuse early rather than fill the disk; ffmpeg's own error is caught as well."""
    try:
        free = shutil.disk_usage(fs_path(path.parent)).free
    except OSError as exc:
        raise ActionError(f"cannot tell the free space: {exc.strerror or exc}") from exc
    if free < size + _SPARE_ROOM:
        raise fsops.DiskFull(f"there is no room for a copy of {display_path(path)}")


def _create_empty(temp: Path) -> FileSignature:
    """Create the file ffmpeg will write into. Exclusively: nobody else's file is opened."""
    try:
        handle = _open_temp(temp, os.O_CREAT | os.O_EXCL)
        try:
            return paths.signature(os.fstat(handle))
        finally:
            os.close(handle)
    except OSError as exc:
        raise ActionError(f"cannot create {display_path(temp)}: {exc.strerror or exc}") from exc


def _open_temp(temp: Path, flags: int = 0) -> int:
    if sys.platform == "win32":
        return os.open(fs_path(temp), os.O_RDWR | os.O_BINARY | flags, 0o600)
    return os.open(temp, os.O_RDWR | os.O_NOFOLLOW | flags, 0o600)


def _finish_copy(path: Path, temp: Path) -> None:
    """Give the copy the original's times, permissions and owner, and flush it to disk."""
    try:
        handle = _open_temp(temp)
        try:
            if sys.platform != "win32":
                source, copy = os.lstat(path), os.fstat(handle)
                if (source.st_uid, source.st_gid) != (copy.st_uid, copy.st_gid):
                    os.fchown(handle, source.st_uid, source.st_gid)
            shutil.copystat(fs_path(path), fs_path(temp))
            os.fsync(handle)
        finally:
            os.close(handle)
    except OSError as exc:
        raise ActionError(
            f"cannot finish the copy of {display_path(path)}: {exc.strerror or exc}"
        ) from exc
    fsops.sync_folders(temp.parent)


def _drop_temp(temp: Path, made: FileSignature | None = None) -> None:
    """``fsops.drop_own_temp``, with patience: Windows lets go of a file a killed ffmpeg had
    open, or that a virus scanner is reading, only after a moment."""
    for pause in (0.05, 0.1, 0.25, 0.5, 1.0):
        try:
            fsops.drop_own_temp(temp, made)
            return
        except SafetyError:
            raise
        except ActionError:
            time.sleep(pause)
    fsops.drop_own_temp(temp, made)


# --- two moves, seen as one -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Swap:
    """The file at ``place`` goes to ``away``, then the one at ``source`` takes its place.

    Fixing tags: the original goes to the quarantine and the copy comes from its temporary
    name. Undoing it: the tagged file goes to the quarantine and the original comes from there.
    """

    place: Path
    away: Path
    source: Path
    outgoing: FileSignature
    outgoing_hash: bytes
    incoming: FileSignature
    incoming_hash: bytes


class SwapState(StrEnum):
    """How far an interrupted swap got, by the content found at its three places."""

    NOT_STARTED = "not_started"
    HALFWAY = "halfway"
    DONE = "done"
    UNCLEAR = "unclear"


def carry_out(swap: Swap) -> FileSignature:
    """Both moves, neither replacing anything. Returns the signature of the file in place.

    Any error but ``fsops.MisplacedFile`` means that both files are where they were: when the
    second move fails, the first is taken back at once.
    """
    gone = fsops.move_no_replace(swap.place, swap.away, swap.outgoing)
    try:
        return fsops.move_no_replace(swap.source, swap.place, swap.incoming)
    except MediaSiftError:
        _return(swap, gone)
        raise


def _return(swap: Swap, gone: FileSignature) -> None:
    try:
        fsops.move_no_replace(swap.away, swap.place, gone)
    except fsops.MisplacedFile:
        raise
    except MediaSiftError as exc:
        raise fsops.MisplacedFile(
            f"{display_path(swap.place)} could not be put back ({exc}); it is at "
            f"{display_path(swap.away)}",
            swap.away,
        ) from exc


def swap_of(op: Operation) -> Swap | None:
    """The swap of a logged tag fix or of its undo; None when the log does not say enough."""
    tagged = tagged_of(op)
    if tagged is None or op.signature is None or op.full_hash is None or op.dst is None:
        return None
    original = (op.signature, op.full_hash)
    if op.action is OpAction.RETAG:
        temp = temp_of(op)
        return None if temp is None else Swap(op.src, op.dst, temp, *original, *tagged)
    away = away_of(op)
    return None if away is None else Swap(op.dst, away, op.src, *tagged, *original)


def swap_state(swap: Swap) -> SwapState:
    """Decide by content, never by name alone. Changes nothing."""
    place, away = _content(swap.place), _content(swap.away)
    source_there = fsops.stat_or_none(swap.source) is not None
    if place == swap.incoming_hash and away == swap.outgoing_hash and not source_there:
        return SwapState.DONE
    if place == swap.outgoing_hash and away is None:
        return SwapState.NOT_STARTED
    if place is None and away == swap.outgoing_hash:
        return SwapState.HALFWAY
    return SwapState.UNCLEAR


def _content(path: Path) -> bytes | None:
    """The hash of a file, None when nothing has that name. Links and folders raise."""
    return None if fsops.stat_or_none(path) is None else fsops.hash_file(path)


def take_back(swap: Swap, root: Root) -> None:
    """Finish an interrupted swap backwards: the file that was there comes back."""
    base.check_restorable(swap.place, root)
    fsops.refuse_links(swap.place, root.path)
    fsops.refuse_links(swap.away, root.path)
    fsops.move_no_replace(swap.away, swap.place, fsops.regular_signature(swap.away))


def drop_unfinished(oplog: OperationLog, session: OpSession) -> None:
    """After a crash: remove the copy that was being made and had not been logged yet."""
    making = session.summary.get(MAKING)
    if not isinstance(making, str):
        return
    temp = Path(making)
    if any(temp_of(op) == temp for op in oplog.repo.operations(session.id)):
        return  # logged since: settled with its operation
    try:
        _drop_temp(temp)
    except MediaSiftError as exc:
        oplog.problems.append(f"a temporary copy was left at {display_path(temp)}: {exc}")


# --- undo -----------------------------------------------------------------------------


def prepare_undo(
    db: Database, op: Operation, root: Root, cancel: Callable[[], bool] | None = None
) -> tuple[Swap, PlannedRemoval]:
    """Check both files right before a tag fix is undone. Changes nothing.

    The file in place must still hold what was written, and the quarantine the original.
    Codes: ``stored_missing``, ``stored_changed`` (a person has to look), ``moved_since``
    (organized or renamed after the fix: undo that first), and those of the location checks.
    """
    swap, session = swap_of(op), op.detail.get(SESSION)
    if swap is None or op.dst is None or op.signature is None or not isinstance(session, str):
        raise ActionError(f"operation {op.id} does not say enough to undo it")
    place = op.src
    base.check_restorable(place, root)
    current = _expect_tagged(db, op, place, root, cancel)
    try:
        fsops.parts_below(op.dst, root.path / QUARANTINE_FOLDER)
        fsops.refuse_links(op.dst, root.path)
    except SafetyError as exc:
        code = "stored_missing" if exc.code == "missing" else exc.code
        raise SafetyError(f"the original: {exc}", code=code) from exc
    request = RestoreRequest(StoredFile(op.dst), place, root, op.signature, op.full_hash, cancel)
    original = base.verify_stored(op.dst, request)
    planned = QuarantineBackend().plan_destination(place, root, session)
    undoing = Swap(
        place=place,
        away=planned.dst,
        source=op.dst,
        outgoing=current,
        outgoing_hash=swap.incoming_hash,
        incoming=original,
        incoming_hash=swap.outgoing_hash,
    )
    return undoing, planned


def _expect_tagged(
    db: Database, op: Operation, place: Path, root: Root, cancel: Callable[[], bool] | None
) -> FileSignature:
    tagged = tagged_of(op)
    moved_to = _moved_since(db, op)
    if moved_to is not None:
        raise SafetyError(
            f"{display_path(place)} was moved to {display_path(moved_to)} after its tags were "
            "fixed; undo that first",
            code="moved_since",
        )
    try:
        fsops.refuse_links(place, root.path)
        digest, current = _hash(place, cancel)
        checks.refuse_read_only(place)
    except SafetyError as exc:
        codes = {"missing": "stored_missing", "file_read_only": "file_read_only"}
        raise SafetyError(str(exc), code=codes.get(exc.code, "stored_changed")) from exc
    if tagged is None or current.size != tagged[0].size or digest != tagged[1]:
        raise SafetyError(
            f"{display_path(place)} has changed since its tags were fixed", code="stored_changed"
        )
    return current


def _moved_since(db: Database, op: Operation) -> Path | None:
    """Where the index has the file now, when it is no longer where its tags were fixed."""
    if op.file_id is None or fsops.stat_or_none(op.src) is not None:
        return None
    record = FilesRepo(db).get_many([op.file_id]).get(op.file_id)
    if record is None or record.status is not FileStatus.PRESENT or record.path == op.src:
        return None
    return record.path if fsops.stat_or_none(record.path) is not None else None


# --- the index ------------------------------------------------------------------------


def index_new_content(
    db: Database,
    file_id: int | None,
    place: Path,
    signature: FileSignature,
    full_hash: bytes,
    metadata: MediaMetadata | None,
) -> None:
    """Bring a file's row up to date after a swap, keeping its id.

    The sound fingerprint stays valid (the sound is proven to be the same), the full hash is
    the new one, and everything else that was computed from the old content is forgotten.
    Never raises: the log and the files are already right, and the next scan sees the rest.
    """
    if file_id is None:
        return
    files = FilesRepo(db)
    try:
        with db.transaction():
            record = files.get_many([file_id]).get(file_id)
            if record is None or record.path != place:
                return
            files.replace_content(file_id, signature, keep=(FEATURE_AFP,))
            state = (signature.size, signature.mtime_ns)
            FeaturesRepo(db).put_many(
                [FeatureValue(file_id, FEATURE_FULL, FULL_VERSION, full_hash, *state)]
            )
            if metadata is not None:
                reader = AudioReader
                value = MetadataValue(file_id, reader.name, reader.version, metadata, *state)
                MetadataRepo(db).put_many([value])
    except LibraryError as exc:
        log.warning("the index row of %s was not updated: %s", display_path(place), exc)


def read_metadata(path: Path) -> MediaMetadata | None:
    """The tags of a file for its index row; None when they cannot be read now.

    Undo and recovery must work without ffmpeg. The next metadata pass reads them then.
    """
    try:
        return AudioReader().read_metadata(path)
    except ReaderError as exc:
        log.info("the tags of %s are read later: %s", display_path(path), exc)
        return None


# --- is the copy faithful? ------------------------------------------------------------

Fact = tuple[str, str]
"""One thing stored in a file besides its sound: its name in the format, and its content."""


@dataclass(frozen=True, slots=True)
class _Inside:
    """What a file holds besides sound, taken from its own bytes.

    ``facts`` counts equal entries, so a repeated tag that is dropped once shows too.
    """

    container: str
    facts: Counter[Fact]
    id3_version: int | None = None
    id3v1: bytes | None = None
    vbr_header: bool = False
    brand: str | None = None
    text_tracks: int = 0


@dataclass(frozen=True, slots=True)
class _Look:
    """Everything the original and its copy are compared by."""

    probe: ffmpeg.Probe
    inside: _Inside
    hashes: tuple[tuple[str, str], ...]
    chapters: tuple[ffmpeg.Chapter, ...]

    def tags(self) -> list[Mapping[str, str]]:
        """The tags as ffprobe names them; those that belong to the file first."""
        audio = self.probe.audio
        stream = audio.tags if audio is not None else {}
        both = [self.probe.container_tags, stream]
        return both[::-1] if self.inside.container == "ogg" else both


def _look(
    path: Path, container: str, cancel: Callable[[], bool], *, copy_of: Path | None = None
) -> _Look:
    """Read a file in every way it is compared by. ``unavailable`` is the only ReaderError."""
    try:
        return _Look(
            ffmpeg.probe(path, cancelled=cancel),
            _look_inside(path, container),
            ffmpeg.stream_hashes(path, cancelled=cancel),
            ffmpeg.chapters(path, cancelled=cancel),
        )
    except ReaderError as exc:
        if exc.kind == "unavailable":
            raise
        if copy_of is not None:
            message = f"the copy of {display_path(copy_of)} with new tags cannot be read: {exc}"
            raise SafetyError(message, code="not_faithful") from exc
        raise SafetyError(f"{display_path(path)}: {exc}", code="unreadable") from exc


def _expect_suitable(path: Path, look: _Look) -> None:
    """Refuse what is known beforehand not to survive being copied by ffmpeg."""
    shown, inside, probe = display_path(path), look.inside, look.probe
    try:
        metadata_from_probe(probe)
    except ReaderError as exc:
        raise SafetyError(f"{shown}: {exc}", code="unsupported") from exc
    if _PROBED[inside.container] not in probe.format_names:
        raise SafetyError(f"{shown} is not the kind of file its name says", code="unsupported")
    if [kind for kind, _digest in look.hashes].count("a") != 1:
        raise SafetyError(f"{shown} has more than one sound track", code="unsupported")
    if inside.container == "ogg":
        if probe.audio is None or probe.audio.codec not in _OGG_CODECS:
            raise SafetyError(f"{shown} is an unusual Ogg file", code="unsupported")
        if len(look.hashes) > 1:
            raise SafetyError(
                f"{shown} has a cover, which ffmpeg cannot write into an Ogg file",
                code="unsupported",
            )
    if inside.text_tracks > (1 if look.chapters else 0):
        raise SafetyError(f"{shown} has a text track besides its chapters", code="unsupported")
    if inside.id3v1 is not None and _id3v1_says_more(inside.id3v1, probe):
        raise SafetyError(
            f"the old ID3v1 tag at the end of {shown} says something its other tag does not, "
            "and it would be lost",
            code="unsupported",
        )


# Written by the program that wrote the file about itself, or following from the format.
_STAMPS = frozenset(
    {"encoder", "major_brand", "minor_version", "compatible_brands", "handler_name", "vendor_id"}
)
_STAMP_FACTS = frozenset({"ENCODER", "\xa9too"})
_GENRE_FACTS = frozenset({"TCON", "gnre", "\xa9gen"})
_LENGTH_TOLERANCE = 0.05
"""Seconds. An MP3 without a header is measured by its size, which gives a rough length."""


def _expect_faithful(
    path: Path,
    before: _Look,
    after: _Look,
    keys: Mapping[str, str],
    changes: Mapping[str, str | None],
) -> None:
    """Refuse the copy unless it differs from the original in the asked tags only."""

    def refuse(what: str, code: str) -> SafetyError:
        return SafetyError(
            f"ffmpeg cannot change the tags of {display_path(path)} and keep the rest: {what}; "
            "the file was left as it was",
            code=code,
        )

    def of(look: _Look, kind: str) -> list[str]:
        return [digest for found, digest in look.hashes if found == kind]

    if of(before, "a") != of(after, "a") or _sound_facts(before) != _sound_facts(after):
        raise refuse("the sound would change", "sound_changed")
    if of(before, "v") != of(after, "v"):
        raise refuse("the cover would change", "cover_changed")
    if not _same_length(before.probe.duration, after.probe.duration):
        raise refuse("the length would change", "length_changed")
    if not _same_chapters(before.chapters, after.chapters):
        raise refuse("the chapters would change", "chapters_changed")
    lost = _differences(before, after, keys)
    if lost:
        raise refuse(f"it would lose or change {', '.join(lost[:5])}", "tags_lost")
    found = read_tags(after.probe)
    for name, text in changes.items():
        if _tag(after, keys[name]) != text or found.get(name) != text:
            raise refuse(f"the new {name} does not read back as given", "not_written")
    v1 = after.inside.id3v1
    if v1 is not None and _id3v1_says_more(v1, after.probe):
        raise refuse("the old ID3v1 tag would not match", "not_written")


def _sound_facts(look: _Look) -> tuple[object, ...]:
    audio = look.probe.audio
    return () if audio is None else (audio.codec, audio.sample_rate, audio.channels)


def _same_length(before: float | None, after: float | None) -> bool:
    if before is None or after is None:
        return before == after
    return abs(before - after) <= _LENGTH_TOLERANCE


def _same_chapters(before: tuple[ffmpeg.Chapter, ...], after: tuple[ffmpeg.Chapter, ...]) -> bool:
    """Times may move by a millisecond or two: formats round them differently."""
    return len(before) == len(after) and all(
        a.title == b.title and abs(a.start - b.start) <= 2 and abs(a.end - b.end) <= 2
        for a, b in zip(before, after, strict=True)
    )


def _differences(before: _Look, after: _Look, keys: Mapping[str, str]) -> list[str]:
    """Names of what is not the same in both files, the changed tags left out."""
    container = before.inside.container
    changed = frozenset().union(*(_raw_names(container, key) for key in keys.values()))

    def rest(look: _Look) -> Counter[Fact]:
        return Counter(
            {
                fact: count
                for fact, count in look.inside.facts.items()
                if fact[0].casefold() not in changed and fact[0] not in _STAMP_FACTS
            }
        )

    old, new = rest(before), rest(after)
    lost, added = old - new, new - old
    if (lost or added) and not _same_genre(lost, added, before, after):
        return sorted({name for name, _value in (*lost, *added)})
    lower = {key.lower() for key in keys.values()} | _STAMPS
    for ours, theirs in zip(before.tags(), after.tags(), strict=True):
        names = (ours.keys() | theirs.keys()) - lower
        different = sorted(name for name in names if ours.get(name) != theirs.get(name))
        if different:
            return different
    return []


def _same_genre(lost: Counter[Fact], added: Counter[Fact], before: _Look, after: _Look) -> bool:
    """A genre kept as a number ("(17)") is written by its name ("Rock"): the same genre."""
    if len(lost) != 1 or len(added) != 1:
        return False
    [(old_name, old)], [(new_name, new)] = lost, added
    number = old_name == "gnre" or re.fullmatch(r"\(?\d{1,3}\)?", old) is not None
    return (
        number
        and {old_name, new_name} <= _GENRE_FACTS
        and _tag(before, "genre") == _tag(after, "genre") == new
    )


# --- which tag is meant ---------------------------------------------------------------

_ID3_NAMES: Mapping[str, tuple[str, ...]] = {
    "artist": ("tpe1",),
    "album": ("talb",),
    "title": ("tit2",),
    "track": ("trck",),
    "album_artist": ("tpe2",),
    "disc": ("tpos",),
    "genre": ("tcon",),
    "date": ("tdrc", "tyer", "tdat", "time"),
}
_MP4_NAMES: Mapping[str, tuple[str, ...]] = {
    "artist": ("\xa9art",),
    "album": ("\xa9alb",),
    "title": ("\xa9nam",),
    "track": ("trkn",),
    "album_artist": ("aart",),
    "disc": ("disk",),
    "genre": ("\xa9gen", "gnre"),
    "date": ("\xa9day",),
}
_VORBIS_NAMES: Mapping[str, tuple[str, ...]] = {
    "album_artist": ("albumartist",),
    "track": ("tracknumber",),
    "disc": ("discnumber",),
}


def _key_in_use(look: _Look, name: str) -> str:
    """The name ffmpeg has for this field in this file, so that no second tag is added.

    ``readers.audio.TAG_KEYS`` lists the names in the order they are read.
    """
    known = [
        key for key in TAG_KEYS[name] if any(tags.get(key, "").strip() for tags in look.tags())
    ]
    key = known[0] if known else TAG_KEYS[name][0]
    # ID3 frames that ffmpeg has no word for keep their own name, which is in capitals.
    return key.upper() if key in ("tyer", "tdrc", "tpos") else key


def _tag(look: _Look, key: str) -> str | None:
    """The text of one tag, exactly as ffprobe gives it."""
    return next((tags[key.lower()] for tags in look.tags() if key.lower() in tags), None)


def _raw_names(container: str, key: str) -> frozenset[str]:
    """The names, in small letters, the tag ``key`` has inside a file of this kind."""
    key = key.lower()
    if container == "mp3":
        return frozenset({*_ID3_NAMES.get(key, (key,)), f"txxx:{key}"})
    if container == "mp4":
        return frozenset(_MP4_NAMES.get(key, ()))
    return frozenset({key, *_VORBIS_NAMES.get(key, ())})


# --- the old ID3v1 tag ----------------------------------------------------------------

_V1_TEXTS = {"title": (3, 33), "artist": (33, 63), "album": (63, 93), "date": (93, 97)}
_V1_ENCODINGS = ("utf-8", "latin-1", "cp1252", "cp1256")
_V1_NO_GENRE = frozenset({12, 255})  # "Other", and none


def _id3v1_says_more(tag: bytes, probe: ffmpeg.Probe) -> bool:
    """True unless every field is empty or a cut or garbled ("????") form of the other tag's."""
    tags = probe.container_tags
    comment, track = tag[97:127], None
    if comment[28] == 0 and comment[29] != 0:  # ID3v1.1
        comment, track = comment[:28], comment[29]
    texts = {name: tag[start:end] for name, (start, end) in _V1_TEXTS.items()}
    texts["comment"] = comment
    if any(not _shortens(old, tags.get(name)) for name, old in texts.items()):
        return True
    if track is not None:
        number = re.match(r"\s*0*(\d+)", tags.get("track", ""))
        if number is None or int(number[1]) != track:
            return True
    return tag[127] not in _V1_NO_GENRE and "genre" not in tags


def _shortens(old: bytes, full: str | None) -> bool:
    old = old.split(b"\0")[0].rstrip()
    if not old:
        return True
    text = full or ""
    return any(text.encode(name, "replace").startswith(old) for name in _V1_ENCODINGS)


def _is_plain(probe: ffmpeg.Probe, changes: Mapping[str, str | None]) -> bool:
    """True when an ID3v1 tag can hold the new text: it has no character set of its own."""
    tags = {**probe.container_tags, **changes}
    return all((tags.get(name) or "").isascii() for name in (*_V1_TEXTS, "comment"))


# --- taking files apart ---------------------------------------------------------------
#
# Only what is needed to list what a file holds besides sound. Whatever these do not
# understand completely is refused: a tag that cannot be listed cannot be proven kept.


class _Strange(ValueError):
    """The file is written in a way that is not understood here."""


def _look_inside(path: Path, container: str) -> _Inside:
    readers: Mapping[str, Callable[[BinaryIO], _Inside]] = {
        "mp3": _inside_mp3,
        "flac": _inside_flac,
        "mp4": _inside_mp4,
        "ogg": _inside_ogg,
    }
    try:
        with open(fs_path(path), "rb") as file:
            return readers[container](file)
    except OSError as exc:
        raise ActionError(f"cannot read {display_path(path)}: {exc.strerror or exc}") from exc
    except (_Strange, struct.error, UnicodeDecodeError, IndexError) as exc:
        why = str(exc) if isinstance(exc, _Strange) else "its tags are damaged"
        raise SafetyError(
            f"the tags of {display_path(path)} cannot be changed safely: {why}",
            code="unsupported",
        ) from exc


def _exactly(file: BinaryIO, size: int) -> bytes:
    data = file.read(size)
    if len(data) != size:
        raise _Strange("it ends in the middle of its tags")
    return data


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tail(file: BinaryIO, size: int) -> bytes:
    end = file.seek(0, os.SEEK_END)
    file.seek(max(0, end - size))
    return file.read()


# MP3: an ID3v2 tag, frames of sound (the first may be a header), perhaps an ID3v1 tag.


def _inside_mp3(file: BinaryIO) -> _Inside:
    version, facts = _id3v2(file)
    sound = file.read(4096).lstrip(b"\0")
    header = _vbr_header(sound)
    if header is not None:
        facts.update([("gapless playback", header)])
    tail = _tail(file, 128 + 227)
    id3v1 = tail[-128:] if len(tail) >= 128 and tail[-128:-125] == b"TAG" else None
    rest = tail if id3v1 is None else tail[:-128]
    if rest[-32:-24] == b"APETAGEX":
        raise _Strange("it also has an APE tag, which ffmpeg does not keep")
    if rest.endswith(b"LYRICS200") or rest[-227:-223] == b"TAG+" or rest[-10:-7] == b"3DI":
        raise _Strange("it has another tag at its end, which ffmpeg does not keep")
    return _Inside("mp3", facts, version, id3v1, header is not None)


def _vbr_header(sound: bytes) -> str | None:
    """The gapless numbers in a Xing or Info header, "" for none in it, None without one.

    ffmpeg writes this header anew. Losing the silence an encoder added in front and behind
    would put gaps between the songs of a live album. The encoder's notes about itself in the
    same place (its name, its settings and its own measure of the volume) are not compared.
    """
    at = max(sound.find(b"Xing", 0, 200), sound.find(b"Info", 0, 200))
    if at < 0:  # another kind of header has the length only; ffmpeg replaces it by this one
        return "" if sound.find(b"VBRI", 0, 200) >= 0 else None
    (flags,) = struct.unpack(">I", sound[at + 4 : at + 8])
    at += 8 + 4 * (flags & 1) + 2 * (flags & 2) + 25 * (flags & 4) + (flags & 8) // 2
    extra = sound[at : at + 24]
    if len(extra) < 24 or not extra[:4].isalnum():
        return ""
    padding = int.from_bytes(extra[21:24], "big")
    return f"{padding >> 12}+{padding & 0xFFF}" if padding else ""


_ID3_TEXT = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}
_FRAME_ID = re.compile(rb"[A-Z][A-Z0-9]{3}")


def _id3v2(file: BinaryIO) -> tuple[int | None, Counter[Fact]]:
    """The version and frames of the tag; ``file`` is left at the sound after it."""
    file.seek(0)
    head = file.read(10)
    if head[:3] != b"ID3":
        file.seek(0)
        return None, Counter()
    version, flags = head[3], head[5]
    if version not in (3, 4):
        raise _Strange(f"it has an ID3v2.{version} tag, which ffmpeg cannot write")
    if flags & 0x7F or (flags and version == 4):
        raise _Strange("its ID3 tag uses features that ffmpeg does not keep")
    body = _exactly(file, _syncsafe(head[6:10]))
    if flags:  # ID3v2.3 as a whole "unsynchronised"
        body = body.replace(b"\xff\x00", b"\xff")
    if file.read(3) == b"ID3":
        raise _Strange("it has two ID3v2 tags")
    file.seek(-3, os.SEEK_CUR)
    return version, Counter(_id3_frames(body, version))


def _syncsafe(data: bytes) -> int:
    if any(byte & 0x80 for byte in data):
        raise _Strange("its ID3 tag has a wrong size")
    return data[0] << 21 | data[1] << 14 | data[2] << 7 | data[3]


def _id3_frames(body: bytes, version: int) -> Iterator[Fact]:
    at = 0
    while at < len(body) and body[at]:
        head = body[at : at + 10]
        if len(head) < 10 or not _FRAME_ID.fullmatch(head[:4]):
            raise _Strange("its ID3 tag has something in it that is not a frame")
        size = _syncsafe(head[4:8]) if version == 4 else int.from_bytes(head[4:8], "big")
        payload = body[at + 10 : at + 10 + size]
        if len(payload) != size or not size or head[9]:
            raise _Strange("its ID3 tag has a damaged, compressed or encrypted frame")
        yield _id3_fact(head[:4].decode("ascii"), payload, version)
        at += 10 + size
    if any(body[at:]):
        raise _Strange("its ID3 tag has something behind its frames")


def _id3_fact(name: str, payload: bytes, version: int) -> Fact:
    if name == "TXXX":
        described, text = _id3_split(payload[0], payload[1:])
        return f"TXXX:{described}", _id3_text(payload[0], text)
    if name[0] == "T":
        return name, _id3_text(payload[0], payload[1:])
    if name in ("COMM", "USLT"):
        described, text = _id3_split(payload[0], payload[4:])
        language = payload[1:4].decode("latin-1")
        return f"{name}:{language}:{described}", _id3_text(payload[0], text)
    if name == "APIC":
        _mime, _nul, rest = payload[1:].partition(b"\0")
        described, picture = _id3_split(payload[0], rest[1:])
        return f"APIC:{rest[0]}:{described}", _digest(picture)
    if name == "CHAP":
        _element, _nul, rest = payload.partition(b"\0")
        start, end = struct.unpack(">II", rest[:8])
        return name, f"{start}-{end} {sorted(_id3_frames(rest[16:], version))}"
    if name == "CTOC":
        _element, _nul, rest = payload.partition(b"\0")
        inner = rest[2:].split(b"\0", rest[1])
        return name, f"{rest[1]} {sorted(_id3_frames(inner[-1], version))}"
    return name, _digest(payload)


def _id3_text(encoding: int, data: bytes) -> str:
    """The text; several values of one frame stay apart, by a NUL."""
    if encoding not in _ID3_TEXT:
        raise _Strange("its ID3 tag has text in an unknown character set")
    return data.decode(_ID3_TEXT[encoding]).replace("\ufeff", "").rstrip("\0")


def _id3_split(encoding: int, data: bytes) -> tuple[str, bytes]:
    """A description that ends with a NUL, and what follows it."""
    width = 2 if encoding in (1, 2) else 1
    for at in range(0, len(data) - width + 1, width):
        if not any(data[at : at + width]):
            return _id3_text(encoding, data[:at]), data[at + width :]
    raise _Strange("its ID3 tag has a frame without an end")


# FLAC: blocks. Ogg: packets. Both hold Vorbis comments.

_FLAC_INFO, _FLAC_PADDING, _FLAC_SEEK, _FLAC_COMMENTS, _FLAC_PICTURE = 0, 1, 3, 4, 6


def _inside_flac(file: BinaryIO) -> _Inside:
    if file.read(4) != b"fLaC":
        raise _Strange("it does not start like a FLAC file")
    facts: Counter[Fact] = Counter()
    last = False
    while not last:
        head = _exactly(file, 4)
        last, kind = bool(head[0] & 0x80), head[0] & 0x7F
        block = _exactly(file, int.from_bytes(head[1:4], "big"))
        if kind == _FLAC_COMMENTS:
            facts.update(_vorbis_comments(block)[0])
        elif kind == _FLAC_PICTURE:
            facts.update([_flac_picture(block)])
        elif kind == _FLAC_INFO:
            facts.update([("sound facts", block.hex())])
        elif kind not in (_FLAC_PADDING, _FLAC_SEEK):
            facts.update([(f"FLAC block {kind}", _digest(block))])
    if _tail(file, 128)[:3] == b"TAG":
        raise _Strange("it also has an ID3 tag, which ffmpeg does not keep")
    return _Inside("flac", facts)


def _flac_picture(block: bytes) -> Fact:
    kind, size = struct.unpack(">II", block[:8])
    at = 8 + size
    (size,) = struct.unpack(">I", block[at : at + 4])
    described = block[at + 4 : at + 4 + size].decode("utf-8")
    at += 4 + size + 16
    (size,) = struct.unpack(">I", block[at : at + 4])
    return f"PICTURE:{kind}:{described}", _digest(block[at + 4 : at + 4 + size])


def _vorbis_comments(data: bytes) -> tuple[list[Fact], bytes]:
    """The comments, their names in capitals, and the bytes behind them."""
    (size,) = struct.unpack("<I", data[:4])
    at = 4 + size
    (count,) = struct.unpack("<I", data[at : at + 4])
    at += 4
    facts = []
    for _ in range(count):
        (size,) = struct.unpack("<I", data[at : at + 4])
        text = data[at + 4 : at + 4 + size]
        if len(text) != size:
            raise _Strange("its comments are cut off")
        name, _equals, value = text.decode("utf-8").partition("=")
        facts.append((name.upper(), value))
        at += 4 + size
    return facts, data[at:]


def _inside_ogg(file: BinaryIO) -> _Inside:
    """The headers of the only stream, and where its sound ends."""
    packets: list[bytes] = []
    partial, length = b"", -1
    streams = 0
    while head := file.read(27):
        if len(head) < 27 or head[:4] != b"OggS":
            raise _Strange("it has something in it that is not Ogg")
        streams += bool(head[5] & 2)
        if streams != 1:
            raise _Strange("it holds more than one Ogg stream")
        (granule,) = struct.unpack("<q", head[6:14])
        length = granule if granule >= 0 else length
        sizes = _exactly(file, head[26])
        if len(packets) >= 3:
            file.seek(sum(sizes), os.SEEK_CUR)
            continue
        for size in sizes:
            partial += _exactly(file, size)
            if size < 255:
                packets.append(partial)
                partial = b""
    if len(packets) < 2:
        raise _Strange("its headers are missing")
    vorbis = packets[1].startswith(b"\x03vorbis")
    if not vorbis and not packets[1].startswith(b"OpusTags"):
        raise _Strange("it is neither Vorbis nor Opus")
    comments, rest = _vorbis_comments(packets[1][7 if vorbis else 8 :])
    if any(rest.strip(b"\0")) and not vorbis:
        raise _Strange("it has data behind its comments, which ffmpeg does not keep")
    facts = Counter(comments)
    facts.update([("sound facts", _digest(packets[0])), ("length", str(length))])
    if vorbis:
        facts.update([("codec setup", _digest(packets[2]))])
    return _Inside("ogg", facts)


# MP4: atoms in atoms. What iTunes stores is in moov/udta/meta/ilst.

_MP4_LIMIT = 64 * 1024 * 1024
"""Largest "moov" read into memory. An audio book of a day has a few megabytes."""
_MP4_FILLING = frozenset({"free", "skip", "wide"})


def _inside_mp4(file: BinaryIO) -> _Inside:
    facts: Counter[Fact] = Counter()
    brand, moov = None, None
    end = file.seek(0, os.SEEK_END)
    at = 0
    while at < end:
        file.seek(at)
        name, header, size = _atom_head(file.read(16), end - at)
        if name == "ftyp":
            brand = _exactly_at(file, at + header, 4).decode("latin-1")
            facts.update([("ftyp", brand)])
        elif name == "moov":
            if moov is not None or size > _MP4_LIMIT:
                raise _Strange("it is an unusual MP4 file")
            moov = _exactly_at(file, at + header, size - header)
        elif name not in _MP4_FILLING and name != "mdat":
            facts.update([(name, _digest(_exactly_at(file, at, min(size, _MP4_LIMIT))))])
        at += size
    if moov is None:
        raise _Strange("it has no description of its sound")
    texts = 0
    for name, body in _atoms(moov):
        if name == "trak":
            texts += _mp4_track(body, facts)
        elif name == "udta":
            facts.update(_mp4_user_data(body))
        elif name not in _MP4_FILLING and name not in ("mvhd", "iods"):
            facts.update([(name, _digest(body))])
    usable = brand is not None and re.fullmatch(r"[A-Za-z0-9 ]{4}", brand) is not None
    return _Inside("mp4", facts, brand=brand if usable else None, text_tracks=texts)


def _exactly_at(file: BinaryIO, at: int, size: int) -> bytes:
    file.seek(at)
    return _exactly(file, size)


def _atom_head(head: bytes, room: int) -> tuple[str, int, int]:
    """Name, header size and full size of an atom; ``room`` is what is left for it."""
    size, name = struct.unpack(">I4s", head[:8])
    header = 8
    if size == 1:
        (size,) = struct.unpack(">Q", head[8:16])
        header = 16
    elif size == 0:
        size = room
    if not header <= size <= room:
        raise _Strange("it has a damaged MP4 atom")
    return name.decode("latin-1"), header, size


def _atoms(data: bytes) -> Iterator[tuple[str, bytes]]:
    at = 0
    while len(data) - at >= 8:
        name, header, size = _atom_head(data[at : at + 16], len(data) - at)
        yield name, data[at + header : at + size]
        at += size
    if any(data[at:]):
        raise _Strange("it has a damaged MP4 atom")


def _mp4_track(body: bytes, facts: Counter[Fact]) -> int:
    """Note one track. Returns 1 for a text track, which chapters are allowed to be.

    ``media_time`` is the silence an encoder put in front of the sound.
    """
    parts = dict(_atoms(body))
    kind = dict(_atoms(parts.get("mdia", b""))).get("hdlr", b"")[8:12].decode("latin-1")
    if kind in ("text", "sbtl"):
        return 1
    edits = dict(_atoms(parts.get("edts", b""))).get("elst", b"")
    starts = [str(start) for start in _media_times(edits) if start]
    facts.update([("track", f"{kind} {' '.join(starts)}")])
    if "udta" in parts:
        facts.update([("track data", _digest(parts["udta"]))])
    return 0


def _media_times(edits: bytes) -> Iterator[int]:
    if not edits:
        return
    count = int.from_bytes(edits[4:8], "big")
    form = ">Qq4x" if edits[0] == 1 else ">Ii4x"
    size = struct.calcsize(form)
    for number in range(count):
        at = 8 + number * size
        yield struct.unpack(form, edits[at : at + size])[1]


def _mp4_user_data(body: bytes) -> Iterator[Fact]:
    # QuickTime allows four zero bytes at the end of this list.
    for name, content in _atoms(body):
        if name == "meta":
            yield from _mp4_meta(content[4:])
        elif name not in _MP4_FILLING and name != "chpl":  # chapters are compared by ffprobe
            yield name, _digest(content)


def _mp4_meta(body: bytes) -> Iterator[Fact]:
    for name, content in _atoms(body):
        if name == "ilst":
            for item, values in _atoms(content):
                yield from _mp4_item(item, values)
        elif name not in _MP4_FILLING and name != "hdlr":
            yield f"meta/{name}", _digest(content)


def _mp4_item(name: str, body: bytes) -> Iterator[Fact]:
    parts = list(_atoms(body))
    if name == "----":
        name = ":".join(
            ["----", *(content[4:].decode("utf-8") for kind, content in parts if kind != "data")]
        )
    for kind, content in parts:
        if kind != "data":
            continue
        value = content[8:]
        if name in ("trkn", "disk"):
            value = value.rstrip(b"\0")
        yield name, value.decode("utf-8") if name.startswith("\xa9") else _digest(value)


__all__: Sequence[str] = [
    "DISK_FULL",
    "FIELDS",
    "FORMATS",
    "RETAG",
    "PlannedEdit",
    "RefusedEdit",
    "RetagPlan",
    "RetagReport",
    "RetagResult",
    "Swap",
    "SwapState",
    "TagEdit",
    "carry_out",
    "drop_unfinished",
    "index_new_content",
    "plan_retag",
    "prepare_undo",
    "read_metadata",
    "retag_files",
    "swap_of",
    "swap_state",
    "take_back",
]
