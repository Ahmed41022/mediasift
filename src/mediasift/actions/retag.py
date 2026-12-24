"""Fix tags of sound files: a corrected copy takes a file's place, logged first, undoable.

**The original is never written to.** For every edit, as late as possible:

1. The checks of phase 2 that need no keeper: the file is unchanged since the scan, regular,
   not read-only, has one name only (a hard link would keep the old tags), and lies in its
   enabled, writable root and not in a quarantine.
2. A copy with the new tags is written under a temporary name of MediaSift's own in the same
   folder. Nothing is encoded again. MP3 and FLAC files are written by ``tagfile``, which
   replaces the changed tags only and copies every other byte; MP4 and Ogg files by ffmpeg.
   The copy gets the original's times and permissions and is flushed to disk.
3. The copy is proven faithful, or refused. The writer is not trusted, and ffmpeg silently drops
   what it does not know: so both files are read again by ffprobe and taken apart by
   ``tagfile.look_inside``. Every ID3 frame, FLAC block, comment and MP4 item other than the
   changed ones must be in both, with the same content. The encoded sound, the covers and the
   chapters must be equal too, in an MP3 or FLAC file even every byte outside the tag block,
   and the new tags must read back exactly as asked. Any difference removes the temporary copy
   and refuses the edit; nothing else was touched.
4. A ``retag`` is committed as ``pending``, with both places, both hashes and the temporary name.
5. The original is renamed into the quarantine, then the copy into its place, neither replacing
   anything. When the second move fails, the original goes back at once.
6. ``done`` is committed together with the index row: it keeps its id, and only the sound
   fingerprint of the old content stays valid, because the sound is proven to be the same.

What a tagged copy does not keep: in MP4 and Ogg files the name of the program that wrote them
(``encoder``, the vendor of the comments) and padding. In an MP3 an old ID3v1 tag gets the new
text, or a blank where it cannot hold it (it has no character set), and is otherwise kept. On
Windows, the copy has the access rights of any new file in the folder and no alternate streams
(such as the mark of a download). Undo brings the original back with all of it.

Undo (``prepare_undo``) and recovery (``swap_state``) see the same pair of moves, a ``Swap``.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, BinaryIO

from mediasift.actions import checks, fsops, manifest, tagfile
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
from mediasift.actions.tagfile import WRITTEN, CannotHold, Edit, Fact, Inside, Strange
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
from mediasift.core.types import (
    FileRecord,
    FileSignature,
    FileStatus,
    MatchKind,
    MediaMetadata,
    Root,
)
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.oplog import (
    NewOperation,
    OpAction,
    Operation,
    OpLogRepo,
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
        _expect_suitable(path, before, edit.changes)
        edits = [Edit(name, _key_in_use(before, name), text) for name, text in edit.changes.items()]
        old = {each.name: _tag(before, each.key) for each in edits}
        if old == dict(edit.changes):
            raise _no_change(path)
        digest = self._hash(path, current)
        _expect_room(path, current.size)
        temp = path.parent / fsops.temp_name()
        self._note({MAKING: str(temp)})  # so that recovery finds what a crash leaves half made
        made = _create_empty(temp)
        try:
            _write_copy(path, temp, before, edits, self._is_cancelled)
            _finish_copy(path, temp)
            after = _look(temp, container, self._is_cancelled, copy_of=path)
            _expect_faithful(path, before, after, edits)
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
                self._db,
                record.id,
                path,
                placed,
                ready.tagged_hash,
                ready.metadata,
                edition=op.id,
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
    """Create the file the copy is written into. Exclusively: nobody else's file is opened."""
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


def _write_copy(
    path: Path,
    temp: Path,
    before: _Look,
    edits: Sequence[Edit],
    cancel: Callable[[], bool],
) -> None:
    """Fill the empty file ``temp`` with the original and its new tags."""
    container, shown = before.inside.container, display_path(path)
    try:
        if container in WRITTEN:
            with _reading(path) as source, os.fdopen(_open_temp(temp), "wb") as target:
                tagfile.rewrite(source, target, container, edits, _stopper(cancel))
            return
        tags = {edit.key: edit.text for edit in edits}
        brand = before.inside.brand
        ffmpeg.write_tagged_copy(path, temp, container, tags, brand, cancelled=cancel)
    except OSError as exc:
        kind = fsops.DiskFull if exc.errno in fsops.FULL_ERRORS else ActionError
        raise kind(f"cannot write a copy of {shown}: {exc.strerror or exc}") from exc
    except CannotHold as exc:
        raise SafetyError(
            f"the tags of {shown} cannot be changed: {exc}", code="not_written"
        ) from exc
    except Strange as exc:
        message = f"the tags of {shown} cannot be changed safely: {exc}"
        raise SafetyError(message, code="unsupported") from exc
    except ReaderError as exc:
        if exc.kind == "unavailable":
            raise
        if exc.kind == "disk_full":
            raise fsops.DiskFull(str(exc)) from exc
        message = f"a copy of {shown} with new tags cannot be written: {exc}"
        raise SafetyError(message, code="unsupported") from exc


def _finish_copy(path: Path, temp: Path) -> None:
    """Give the copy the original's times, permissions and owner, and flush it to disk.

    On Windows also its attributes, because a hidden file must not become visible, and its
    creation time.
    """
    try:
        handle = _open_temp(temp)
        try:
            if sys.platform != "win32":
                source, copy = os.lstat(path), os.fstat(handle)
                if (source.st_uid, source.st_gid) != (copy.st_uid, copy.st_gid):
                    os.fchown(handle, source.st_uid, source.st_gid)
            shutil.copystat(fs_path(path), fs_path(temp))
            _copy_windows_facts(path, temp, handle)
            os.fsync(handle)
        finally:
            os.close(handle)
    except OSError as exc:
        raise ActionError(
            f"cannot finish the copy of {display_path(path)}: {exc.strerror or exc}"
        ) from exc
    fsops.sync_folders(temp.parent)


_KEPT_ATTRIBUTES = 0x2 | 0x4 | 0x2000
"""Hidden, system, not to be searched by content."""
_NORMAL = 0x80
_TICKS_TO_1970 = 116_444_736_000_000_000
"""Windows counts time in 100 ns from 1601."""


def _copy_windows_facts(path: Path, temp: Path, handle: int) -> None:
    if sys.platform != "win32":
        return
    import ctypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    source = os.lstat(fs_path(path))
    # Named st_birthtime from Python 3.12 on; st_ctime is the time of creation before.
    created = getattr(source, "st_birthtime_ns", source.st_ctime_ns) // 100 + _TICKS_TO_1970
    ticks = ctypes.c_ulonglong(created)
    kernel.SetFileTime(
        ctypes.c_void_p(msvcrt.get_osfhandle(handle)), ctypes.byref(ticks), None, None
    )  # nice to have: a file system may not keep it
    wanted = source.st_file_attributes & _KEPT_ATTRIBUTES
    if os.lstat(fs_path(temp)).st_file_attributes & _KEPT_ATTRIBUTES == wanted:
        return
    if not kernel.SetFileAttributesW(ctypes.c_wchar_p(fs_path(temp)), wanted or _NORMAL):
        raise ctypes.WinError(ctypes.get_last_error())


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
    *,
    edition: int | None = None,
) -> None:
    """Bring a file's row up to date after a swap, keeping its id.

    The sound fingerprint stays valid (the sound is proven to be the same), so the file stays in
    the groups of its sound. The full hash is the new one, and everything else that was computed
    from the old content is forgotten. ``edition`` is the operation that wrote the tags; without
    it, the one whose tags are there after an undo (``OpLogRepo.edition_of``).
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
            files.replace_content(
                file_id,
                signature,
                edition=OpLogRepo(db).edition_of(file_id) if edition is None else edition,
                keep=(FEATURE_AFP,),
                stays_in=(MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE),
            )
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


@dataclass(frozen=True, slots=True)
class _Look:
    """Everything the original and its copy are compared by."""

    probe: ffmpeg.Probe
    inside: Inside
    hashes: tuple[tuple[str, str], ...]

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
    shown = display_path(copy_of or path)
    try:
        with _reading(path) as file:
            inside = tagfile.look_inside(file, container, _stopper(cancel))
        probe = ffmpeg.probe(path, cancelled=cancel)
        return _Look(probe, inside, ffmpeg.stream_hashes(path, cancelled=cancel))
    except OSError as exc:
        raise ActionError(f"cannot read {display_path(path)}: {exc.strerror or exc}") from exc
    except Strange as exc:
        if copy_of is not None:
            message = f"the copy of {shown} with new tags is damaged: {exc}"
            raise SafetyError(message, code="not_faithful") from exc
        message = f"the tags of {shown} cannot be changed safely: {exc}"
        raise SafetyError(message, code="unsupported") from exc
    except ReaderError as exc:
        if exc.kind == "unavailable":
            raise
        if copy_of is not None:
            message = f"the copy of {shown} with new tags cannot be read: {exc}"
            raise SafetyError(message, code="not_faithful") from exc
        raise SafetyError(f"{shown}: {exc}", code="unreadable") from exc


def _reading(path: Path) -> BinaryIO:
    return os.fdopen(fsops.open_for_reading(path), "rb")


def _stopper(cancel: Callable[[], bool]) -> Callable[[], None]:
    def check() -> None:
        if cancel():
            raise JobCancelled("cancelled")

    return check


def _expect_suitable(path: Path, look: _Look, fields: Iterable[str]) -> None:
    """Refuse what is known beforehand not to come out right."""
    shown, inside, probe = display_path(path), look.inside, look.probe

    def refuse(what: str) -> SafetyError:
        return SafetyError(f"{shown} {what}", code="unsupported")

    try:
        metadata_from_probe(probe)
    except ReaderError as exc:
        raise SafetyError(f"{shown}: {exc}", code="unsupported") from exc
    if _PROBED[inside.container] not in probe.format_names:
        raise refuse("is not the kind of file its name says")
    if [kind for kind, _digest in look.hashes].count("a") != 1:
        raise refuse("has more than one sound track")
    if inside.container == "ogg":
        if probe.audio is None or probe.audio.codec not in _OGG_CODECS:
            raise refuse("is an unusual Ogg file")
        if len(look.hashes) > 1:
            raise refuse("has a cover, which ffmpeg cannot write into an Ogg file")
    if inside.text_tracks > (1 if probe.chapters else 0):
        raise refuse("has a text track besides its chapters")
    for other, held in inside.others:
        both = sorted(held.intersection(fields))
        if both:
            raise refuse(
                f"also has {other} with its own {' and '.join(both)}, which some players "
                "show; only changing both would help"
            )


# Written by the program that wrote the file about itself, or following from the format.
_STAMPS = frozenset(
    {"encoder", "major_brand", "minor_version", "compatible_brands", "handler_name", "vendor_id"}
)
_STAMP_FACTS = frozenset({"ENCODER", "\xa9too"})
_GENRE_FACTS = frozenset({"gnre", "\xa9gen"})
_LENGTH_TOLERANCE = 0.05
"""Seconds."""


def _expect_faithful(path: Path, before: _Look, after: _Look, edits: Sequence[Edit]) -> None:
    """Refuse the copy unless it differs from the original in the asked tags only."""
    own = before.inside.container in WRITTEN

    def refuse(what: str, code: str) -> SafetyError:
        return SafetyError(
            f"the tags of {display_path(path)} cannot be changed and the rest kept: {what}; "
            "the file was left as it was",
            code=code,
        )

    def of(look: _Look, kind: str) -> list[str]:
        return [digest for found, digest in look.hashes if found == kind]

    if (
        before.inside.outside != after.inside.outside
        or of(before, "a") != of(after, "a")
        or _sound_facts(before) != _sound_facts(after)
    ):
        raise refuse("the sound would change", "sound_changed")
    if of(before, "v") != of(after, "v"):
        raise refuse("the cover would change", "cover_changed")
    # Of a file without a header, ffprobe only estimates the length; there, every byte of the
    # sound was compared.
    if not own and not _same_length(before.probe.duration, after.probe.duration):
        raise refuse("the length would change", "length_changed")
    if not _same_chapters(before.probe.chapters, after.probe.chapters):
        raise refuse("the chapters would change", "chapters_changed")
    lost = _differences(before, after, edits)
    if lost:
        raise refuse(f"it would lose or change {', '.join(lost[:5])}", "tags_lost")
    found = read_tags(after.probe)
    for edit in edits:
        written = _tag(after, _key_in_use(after, edit.name))
        if written != edit.text or found.get(edit.name) != edit.text:
            raise refuse(f"the new {edit.name} does not read back as given", "not_written")
    if own and not tagfile.id3v1_agrees(before.inside.id3v1, after.inside.id3v1, edits):
        raise refuse("the old ID3v1 tag would not match", "not_written")


def _sound_facts(look: _Look) -> tuple[object, ...]:
    audio = look.probe.audio
    return () if audio is None else (audio.codec, audio.sample_rate, audio.channels)


def _same_length(before: float | None, after: float | None) -> bool:
    if before is None or after is None:
        return before == after
    return abs(before - after) <= _LENGTH_TOLERANCE


def _same_chapters(before: tuple[ffmpeg.Chapter, ...], after: tuple[ffmpeg.Chapter, ...]) -> bool:
    """Times may move by a millisecond or two: MP4 rounds them."""
    return len(before) == len(after) and all(
        a.title == b.title and abs(a.start - b.start) <= 2 and abs(a.end - b.end) <= 2
        for a, b in zip(before, after, strict=True)
    )


def _differences(before: _Look, after: _Look, edits: Sequence[Edit]) -> list[str]:
    """Names of what is not the same in both files, the changed tags left out."""
    container = before.inside.container
    changed = frozenset().union(*(tagfile.raw_names(container, edit.key) for edit in edits))

    def rest(look: _Look) -> list[Fact]:
        return [fact for fact in look.inside.facts if fact[0].lower() not in changed]

    if container in WRITTEN:
        different = _raw_differences(before.inside, rest(before), rest(after))
        if container == "mp3" and after.inside.id3_version not in _versions(before, after):
            different = ["the version of the tag"]
        stamps: frozenset[str] = frozenset()
    else:
        different = _copied_differences(rest(before), rest(after), before, after)
        stamps = _STAMPS
    if different:
        return different
    lower = changed | {edit.key.lower() for edit in edits} | stamps
    moved = _moved_text(before.inside)
    for ours, theirs in zip(before.tags(), after.tags(), strict=True):
        for name in sorted((ours.keys() | theirs.keys()) - lower):
            old, new = ours.get(name), theirs.get(name)
            if old != new and (new is None or moved.get(name) != new.strip().lower()):
                return [name]
    return []


def _versions(before: _Look, after: _Look) -> tuple[int | None, ...]:
    """The ID3 versions a copy may have: the old one; the most common one when there was no
    tag; and no tag at all when nothing is left in it."""
    if not after.inside.facts:
        return (None,)
    return (before.inside.id3_version or 3,)


def _raw_differences(inside: Inside, old: list[Fact], new: list[Fact]) -> list[str]:
    """What MediaSift writes itself keeps every byte, and the order. Only the text of a lone
    ID3v1 tag is new: it goes into the ID3v2 tag that would hide it."""
    if inside.id3v1_only:
        new = [fact for fact in new if fact in old or fact[0] not in tagfile.ID3V1_FRAMES]
    if old == new:
        return []
    counted = (Counter(old) - Counter(new)) + (Counter(new) - Counter(old))
    return sorted({name for name, _content in counted}) or ["the order of the tags"]


def _moved_text(inside: Inside) -> dict[str, str]:
    if not inside.id3v1_only or inside.id3v1 is None:
        return {}
    return {name: text.lower() for name, text in tagfile.id3v1_texts(inside.id3v1).items()}


def _copied_differences(old: list[Fact], new: list[Fact], before: _Look, after: _Look) -> list[str]:
    """What ffmpeg copies comes in its own order, without stamps of the old program."""

    def counted(facts: list[Fact]) -> Counter[Fact]:
        return Counter(fact for fact in facts if fact[0] not in _STAMP_FACTS)

    lost, added = counted(old) - counted(new), counted(new) - counted(old)
    if (not lost and not added) or _same_genre(lost, added, before, after):
        return []
    return sorted({name for name, _value in (*lost, *added)})


def _same_genre(lost: Counter[Fact], added: Counter[Fact], before: _Look, after: _Look) -> bool:
    """A genre kept as a number in an MP4 file is written by its name: the same genre."""
    if len(lost) != 1 or len(added) != 1:
        return False
    [(old_name, _old)], [(new_name, new)] = lost, added
    return (
        old_name == "gnre"
        and new_name in _GENRE_FACTS
        and _tag(before, "genre") == _tag(after, "genre") == new
    )


# --- which tag is meant ---------------------------------------------------------------


def _key_in_use(look: _Look, name: str) -> str:
    """The name ffprobe has for this field in this file, so that no second tag is added.

    ``readers.audio.TAG_KEYS`` lists the names in the order they are read.
    """
    known = [
        key for key in TAG_KEYS[name] if any(tags.get(key, "").strip() for tags in look.tags())
    ]
    return known[0] if known else TAG_KEYS[name][0]


def _tag(look: _Look, key: str) -> str | None:
    """The text of one tag, exactly as ffprobe gives it."""
    return next((tags[key] for tags in look.tags() if key in tags), None)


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
