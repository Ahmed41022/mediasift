"""The facade every interface uses: command line, window, web.

Interfaces import this module and ``mediasift.core``, nothing else (an architecture test
enforces it). It returns plain frozen dataclasses, so no database type leaks out and the
layers below can change without breaking an interface.
"""

from __future__ import annotations

import io
import logging
import math
import time
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Self

from PIL import Image

from mediasift.actions.executor import ExecutionReport, execute
from mediasift.actions.importing import ImportItem, ImportReport, import_files
from mediasift.actions.move import MoveItem, MoveReport, move_files
from mediasift.actions.plan import ActionPlan, build_plan
from mediasift.actions.recovery import recover
from mediasift.actions.retag import RetagReport, TagEdit, plan_retag, retag_files
from mediasift.actions.undo import UndoReport
from mediasift.actions.undo import undo as undo_session
from mediasift.core import ffmpeg, installation, paths, storage
from mediasift.core.config import Settings, config_path, library_dir, load_settings
from mediasift.core.errors import (
    ActionError,
    ConfigError,
    ExitCode,
    JobCancelled,
    LibraryBusy,
    LibraryError,
    MediaSiftError,
    ReaderError,
    SafetyError,
)
from mediasift.core.installation import Installation, PartInfo
from mediasift.core.log import close_logging, set_up_logging
from mediasift.core.plugins import Reader
from mediasift.core.types import (
    AUDIO_EXTENSIONS,
    VIDEO_EXTENSIONS,
    Choice,
    DecisionSource,
    FileRecord,
    FileStatus,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    MediaType,
    Root,
)
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, GroupCursor, MatchesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.db.oplog import OpLogRepo, OpSession, OpState, SessionKind
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScanRecord, ScansRepo, ScanState
from mediasift.jobs import CancelToken, JobContext, Progress, cancel_on_sigint
from mediasift.keeper import (
    bitrate_text,
    built_in_engine,
    codec_text,
    ensure_detail_features,
)
from mediasift.keeper.audio_rules import ensure_sound_quality
from mediasift.keeper.image_rules import ensure_quality_features
from mediasift.keeper.ruleset import (
    FileExplanation,
    FolderInfo,
    KeptFile,
    RuleChanges,
    RuleEffect,
    RuleExample,
    RuleInfo,
    RulePreview,
    RuleSet,
    RuleSetInfo,
    RuleStore,
    explain,
    preview,
)
from mediasift.match.audio import SimilarAudioMatcher
from mediasift.match.bursts import BurstMatcher
from mediasift.match.clips import ClipMatcher
from mediasift.match.decisions import (
    SoundEvidence,
    clip_range,
    clock_text,
    json_number,
    range_text,
    suggest_keepers,
)
from mediasift.match.exact import ExactMatcher, ExactResult
from mediasift.match.pairs import companions
from mediasift.match.similar import SimilarImageMatcher
from mediasift.match.sounds import SoundFinder
from mediasift.match.tag_hints import TagHintMatcher
from mediasift.match.video import SimilarVideoMatcher
from mediasift.match.voice import VoiceNoteMatcher
from mediasift.organize.dates import DateConflict, DateInfo, resolve_dates
from mediasift.organize.importing import ImportPlan, import_plan
from mediasift.organize.metadata import ensure_metadata
from mediasift.organize.music import (
    MUSIC_TEMPLATE,
    EditReason,
    Spelling,
    SpellingGroup,
    TagProposal,
    TagReport,
    TrackProblem,
    folders_with_leftovers,
    music_plan,
    propose_tag_edits,
    tag_report,
)
from mediasift.organize.plan import OrganizePlan, chosen_roots, organize_plan
from mediasift.organize.templates import DEFAULT_TEMPLATE, Template
from mediasift.readers import heif, raw
from mediasift.readers.registry import default_readers, reader_for
from mediasift.report import ReportGroup, ReportMember, human_size, write_csv, write_html
from mediasift.scan.scanner import Scanner, ScanResult

__all__ = [
    "MUSIC_TEMPLATE",
    "ActionError",
    "AudioInfo",
    "AudioSummary",
    "CancelToken",
    "ClipSummary",
    "CompanionInfo",
    "ConfigError",
    "ExactSummary",
    "ExitCode",
    "FileDetails",
    "FileExplanation",
    "FolderInfo",
    "GroupCount",
    "GroupInfo",
    "GroupPage",
    "ImageData",
    "Installation",
    "IssueInfo",
    "JobCancelled",
    "JobContext",
    "KeptFile",
    "Library",
    "LibraryBusy",
    "LibraryError",
    "LibraryStats",
    "MediaSiftError",
    "MemberInfo",
    "PageCursor",
    "PartInfo",
    "Progress",
    "ReaderError",
    "ReportSummary",
    "RootInfo",
    "RuleChanges",
    "RuleEffect",
    "RuleExample",
    "RuleInfo",
    "RulePreview",
    "RuleSetInfo",
    "SafetyError",
    "ScanInfo",
    "ScanSummary",
    "SkippedInfo",
    "Spelling",
    "SpellingGroup",
    "TagFix",
    "TagFixInfo",
    "TagFixPlanInfo",
    "TagReportInfo",
    "TaggedFile",
    "TrackProblem",
    "TypeStat",
    "VideoInfo",
    "VideoSummary",
    "Waveform",
    "audio_info",
    "bitrate_text",
    "cancel_on_sigint",
    "choices_to_keep_only",
    "clock_text",
    "codec_text",
    "ffmpeg_problem",
    "human_size",
    "installation_info",
    "leaves_nothing",
    "load_image",
    "load_jpeg",
    "load_video_frame",
    "load_waveform",
    "open_pcm",
    "range_text",
    "video_info",
]

log = logging.getLogger(__name__)

EXACT = MatchKind.EXACT.value
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


# --- plain results ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RootInfo:
    """A folder in the library."""

    id: int
    path: Path
    enabled: bool
    read_only: bool
    prefer_rank: int
    volume_id: str


@dataclass(frozen=True, slots=True)
class IssueInfo:
    """A problem with one path. ``kind`` is a short stable code."""

    path: Path
    kind: str
    message: str


@dataclass(frozen=True, slots=True)
class ScanSummary:
    """What a scan did. ``state`` is done, cancelled or failed."""

    scan_id: int
    state: str
    seen: int
    new: int
    changed: int
    unchanged: int
    moved: int
    missing: int
    restored: int
    placeholders: int
    skipped_links: int
    vanished: int
    errors: int
    by_type: Mapping[str, int]
    unreachable_roots: tuple[int, ...]

    @property
    def cancelled(self) -> bool:
        return self.state == ScanState.CANCELLED.value

    @property
    def has_issues(self) -> bool:
        """True when some files or folders could not be looked at."""
        return self.errors > 0 or bool(self.unreachable_roots)


@dataclass(frozen=True, slots=True)
class ExactSummary:
    """What exact matching did. Hash counts say how much work was new."""

    groups: int
    reclaimable_bytes: int
    hardlink_sets: int
    empty_files: int
    hashed_samples: int
    hashed_full: int
    issue_count: int
    changed_files: int
    issues: tuple[IssueInfo, ...]

    @property
    def has_issues(self) -> bool:
        return self.issue_count > 0 or self.changed_files > 0


@dataclass(frozen=True, slots=True)
class MemberInfo:
    """A file of a group. ``hardlink_of`` is the id of the file this is another name of.

    Members come in the stored order, by distance from the centre; one at distance 0 can come
    before it, so ``centre`` (from the matcher's evidence) is how to find the centre, never
    the position. Exact groups have no centre.

    For videos, read from the evidence and the stored metadata (None when not known):
    ``duration`` in seconds; ``by_sound`` when the member of a whole-video group was confirmed
    by its sound alone (the picture differs: it is never removed automatically);
    ``clip_range`` the ``(start, end)`` in seconds of the long video that a clip shows;
    ``fps``, ``video_codec`` and ``bitrate`` (bits a second, the whole file). ``width`` and
    ``height`` are as shown, for pictures and videos. ``match_note`` says in plain words how
    the member matched (empty when there is nothing more to say than the kind of group).
    ``offset``, for sound files and whole videos, is what to add to a time in the centre, in
    seconds, to find the same moment in this file; None where the evidence has none (the
    centre itself, tag hints, clips, and videos matched by their sound alone).

    For sound files, from the stored metadata: ``duration`` and ``bitrate`` as for videos,
    ``audio_codec``, ``sample_rate`` in Hz, ``channels``, ``lossless``, ``has_cover``, and
    ``artist``, ``album``, ``title`` and ``track`` exactly as the tags say.
    """

    file_id: int
    path: Path
    size: int
    mtime: datetime
    media_type: str
    root_id: int
    hardlink_of: int | None = None
    decision: str | None = None
    decided_by: str | None = None
    reason: str = ""
    centre: bool = False
    duration: float | None = None
    by_sound: bool = False
    clip_range: tuple[float, float] | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    bitrate: int | None = None
    match_note: str = ""
    artist: str | None = None
    album: str | None = None
    title: str | None = None
    track: str | None = None
    audio_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    lossless: bool | None = None
    has_cover: bool | None = None
    offset: float | None = None


@dataclass(frozen=True, slots=True)
class GroupInfo:
    """A set of matching files: those that are there now. ``size`` is the size of one file: of
    the centre when the group has one, as copies that only look alike differ in size."""

    id: int
    kind: str
    size: int
    reclaimable_bytes: int
    members: tuple[MemberInfo, ...]


@dataclass(frozen=True, slots=True)
class PageCursor:
    """Where a page of groups ended. Pass it as ``after`` to get the next page."""

    reclaimable_bytes: int
    group_id: int


@dataclass(frozen=True, slots=True)
class GroupPage:
    """Groups that free most first. ``next`` is None on the last page."""

    groups: tuple[GroupInfo, ...]
    next: PageCursor | None


@dataclass(frozen=True, slots=True)
class TypeStat:
    """Files of one media type and status."""

    media_type: str
    status: str
    count: int
    bytes: int


@dataclass(frozen=True, slots=True)
class ScanInfo:
    """A scan as recorded in the library."""

    id: int
    state: str
    started_at: str
    finished_at: str | None
    counters: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SkippedInfo:
    """Present files of one media type that cannot be read now, and why (a missing program)."""

    media_type: str
    files: int
    reason: str


@dataclass(frozen=True, slots=True)
class LibraryStats:
    """The state of the library. ``exact_run_at`` is None until duplicates were searched.

    ``skipped`` lists what cannot be read now: videos and sound files when ffmpeg is missing.
    Nothing is stored for them, so they are read once the program is there.
    """

    directory: Path
    files: tuple[TypeStat, ...]
    roots: tuple[RootInfo, ...]
    last_scan: ScanInfo | None
    issue_count: int
    groups: int
    reclaimable_bytes: int
    exact_run_at: str | None
    skipped: tuple[SkippedInfo, ...] = ()

    @property
    def present_files(self) -> int:
        return sum(s.count for s in self.files if s.status == FileStatus.PRESENT.value)

    @property
    def present_bytes(self) -> int:
        return sum(s.bytes for s in self.files if s.status == FileStatus.PRESENT.value)


@dataclass(frozen=True, slots=True)
class ReportSummary:
    """What ``export_report`` wrote."""

    groups: int
    files: int
    reclaimable_bytes: int
    csv: Path | None
    html: Path | None


# --- the library ------------------------------------------------------------------------


# --- phases 2 and 3 -----------------------------------------------------------------

KINDS = (
    EXACT,
    SIMILAR,
    BURST,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    SIMILAR_AUDIO,
    VOICE_NOTE,
    AUDIO_TAGS,
) = (
    "exact",
    "similar_image",
    "burst",
    "similar_video",
    "video_clip",
    "similar_audio",
    "voice_note",
    "audio_tags",
)
AUDIO_KINDS = (SIMILAR_AUDIO, VOICE_NOTE, AUDIO_TAGS)
"""The kinds ``find_audio`` searches. A group of ``AUDIO_TAGS`` is a hint: nothing in it was
compared, and nothing in it is ever suggested for removal."""
CHOICES = ("keep", "remove", "undecided")
BACKENDS = ("quarantine", "trash")
VIDEO_THRESHOLD = "normal"
"""How alike whole-video copies must be when ``find_videos`` is given no threshold: the
matcher's "normal" preset (10 bits). A constant, not a setting: ``[similar]`` settings live in
``core/config.py``."""
_SEARCH_COMMANDS = {
    EXACT: "dupes",
    SIMILAR: "similar",
    BURST: "bursts",
    SIMILAR_VIDEO: "videos",
    VIDEO_CLIP: "clips",
    SIMILAR_AUDIO: "audio",
    VOICE_NOTE: "audio",
    AUDIO_TAGS: "audio",
}


@dataclass(frozen=True, slots=True)
class SimilarSummary:
    """What near-duplicate matching did."""

    groups: int
    reclaimable_bytes: int
    images: int
    low_detail: int
    unreadable: int
    unavailable: int


@dataclass(frozen=True, slots=True)
class BurstSummary:
    """What burst matching did. ``dated`` pictures have a time taken."""

    groups: int
    shots: int
    dated: int


@dataclass(frozen=True, slots=True)
class VideoSummary:
    """What whole-video matching did.

    ``videos``: videos compared; ``low_detail``: left out, as mostly black or flat;
    ``sound_only``: members confirmed by their sound alone (never removed automatically);
    ``unreadable``: videos that could not be decoded (stored as their problem until they
    change). ``unavailable`` videos were not read at all because ffmpeg cannot be used, and
    ``unavailable_reason`` says why; it is set whenever ffmpeg cannot be used, even when every
    video had been read before. That is never an exception.
    """

    groups: int
    reclaimable_bytes: int
    videos: int
    low_detail: int
    sound_only: int
    unreadable: int
    unavailable: int
    unavailable_reason: str | None = None

    @property
    def has_issues(self) -> bool:
        """True when some videos could not be read (not when ffmpeg is missing)."""
        return self.unreadable > 0


@dataclass(frozen=True, slots=True)
class ClipSummary:
    """What clip matching did: ``clips`` found in ``groups`` long videos among ``videos``.

    ``reclaimable_bytes`` is the clips' size; clips are never removed automatically.
    ``unreadable``, ``unavailable`` and ``unavailable_reason`` mean what they mean in
    ``VideoSummary``.
    """

    groups: int
    clips: int
    reclaimable_bytes: int
    videos: int
    unreadable: int
    unavailable: int
    unavailable_reason: str | None = None

    @property
    def has_issues(self) -> bool:
        return self.unreadable > 0


@dataclass(frozen=True, slots=True)
class AudioSummary:
    """What searching the sound files did.

    ``groups`` are copies of one recording, ``voice_groups`` near-exact copies of voice notes
    and ``tag_groups`` hints: files with the same artist and title in their tags, which free
    nothing by themselves. ``reclaimable_bytes`` is of the first two together.

    ``files``: sound files that were compared by their sound; of those, ``silent`` have none
    and ``short`` too little to compare, and ``voice_notes`` were compared as voice notes.
    ``tagged``: files with a usable artist and title. ``unreadable``, ``unavailable`` and
    ``unavailable_reason`` mean what they mean in ``VideoSummary``.
    """

    groups: int
    voice_groups: int
    tag_groups: int
    reclaimable_bytes: int
    files: int
    silent: int
    short: int
    voice_notes: int
    tagged: int
    unreadable: int
    unavailable: int
    unavailable_reason: str | None = None

    @property
    def has_issues(self) -> bool:
        """True when some sound files could not be read (not when ffmpeg is missing)."""
        return self.unreadable > 0


@dataclass(frozen=True, slots=True)
class SuggestInfo:
    """Automatic decisions written. The user's own decisions are never changed."""

    kind: str
    groups: int
    skipped: int
    keep: int
    remove: int
    undecided: int


@dataclass(frozen=True, slots=True)
class PlanFile:
    """A file the plan would remove, where it would go, and what is kept instead.

    ``goes_with`` is the Live Photo still that this motion part is removed with, and
    ``reason`` says why a file that no decision asked to remove is in the plan.
    """

    file_id: int
    group_id: int
    path: Path
    destination: Path
    frees: int
    keepers: tuple[Path, ...]
    goes_with: Path | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PlanInfo:
    """What applying the decisions would do. Nothing has changed on disk."""

    kind: str
    backend: str
    groups: int
    bytes_freed: int
    files: tuple[PlanFile, ...]
    warnings: tuple[str, ...]
    refused_groups: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ActionResult:
    """What happened to one file. ``code`` says why a skipped file was left alone."""

    file_id: int | None
    path: Path
    state: str
    code: str | None = None
    message: str = ""
    stored: Path | None = None


@dataclass(frozen=True, slots=True)
class ApplyInfo:
    """The outcome of applying a plan. Every moved file can be brought back with undo."""

    session_id: int | None
    state: str
    bytes_freed: int
    results: tuple[ActionResult, ...]
    problems: tuple[str, ...]

    def count(self, state: str) -> int:
        return sum(1 for result in self.results if result.state == state)


@dataclass(frozen=True, slots=True)
class UndoInfo:
    """The outcome of an undo. ``renamed`` files came back beside a file now at their place.

    ``undone_kind`` is the kind of the session that was undone (see ``SessionInfo``).
    """

    session_id: int
    undone_session: int
    state: str
    results: tuple[ActionResult, ...]
    renamed: tuple[Path, ...]
    problems: tuple[str, ...]
    undone_kind: str = SessionKind.REMOVE.value

    def count(self, state: str) -> int:
        return sum(1 for result in self.results if result.state == state)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """One session of the operation log.

    ``kind`` is remove, organize (with ``music`` true in the summary when it was music),
    import, retag (tags were fixed) or undo.
    """

    id: int
    kind: str
    state: str
    created_at: str
    finished_at: str | None
    summary: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class RecoveryInfo:
    """What was settled after an interrupted session. Empty after a clean exit."""

    settled: int
    needs_attention: tuple[str, ...]


# --- phase 5: organizing ----------------------------------------------------------------

ORGANIZE_TEMPLATE = DEFAULT_TEMPLATE
MEDIA_TYPES = tuple(media.value for media in MediaType)


@dataclass(frozen=True, slots=True)
class OrganizeFile:
    """Where one file would go, and why it gets that name.

    ``date`` is naive local time from ``date_source`` (exif, container, filename, modified);
    ``date_conflict`` says when the file name tells another date. ``changes`` are the name
    changes the template's safety rules made, one line each. ``in_place`` files do not move;
    ``note`` says why when that is not obvious.
    """

    file_id: int
    path: Path
    destination: Path
    in_place: bool
    date: datetime
    date_source: str
    date_only: bool = False
    date_conflict: str | None = None
    changes: tuple[str, ...] = ()
    note: str = ""


def check_template(text: str) -> str | None:
    """Why ``text`` cannot be used as a name template, or None when it can.

    Parses only: no library, no files. For a live check while someone types.
    """
    try:
        Template.parse(text)
    except ConfigError as exc:
        return str(exc)
    return None


@dataclass(frozen=True, slots=True)
class FileDate:
    """The date organizing would use for a file, or ``problem`` saying why there is none."""

    path: Path
    file_id: int | None = None
    date: datetime | None = None
    date_source: str | None = None
    date_only: bool = False
    date_conflict: str | None = None
    problem: str | None = None


@dataclass(frozen=True, slots=True)
class OrganizeRefusal:
    """Something organizing will not move, and why. ``code`` is short and stable."""

    path: Path
    code: str
    message: str
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class OrganizePlanInfo:
    """What organizing would do. Nothing has changed on disk.

    ``leftovers`` (of ``music_plan`` only): folders where covers, lyrics or playlists stay
    behind when their songs move. MediaSift does not move such files.
    """

    target: Path
    template: str
    files: tuple[OrganizeFile, ...]
    refused: tuple[OrganizeRefusal, ...]
    leftovers: tuple[Path, ...] = ()

    @property
    def moves(self) -> tuple[OrganizeFile, ...]:
        """The files that would change place."""
        return tuple(file for file in self.files if not file.in_place)

    @property
    def in_place(self) -> tuple[OrganizeFile, ...]:
        return tuple(file for file in self.files if file.in_place)


@dataclass(frozen=True, slots=True)
class OrganizeInfo:
    """The outcome of organizing. Every moved file can be brought back with ``undo``.

    In ``results``, ``stored`` is where a file went. ``copied`` files went to another
    volume: a verified copy, with the original in its root's quarantine.
    """

    session_id: int | None
    state: str
    results: tuple[ActionResult, ...]
    copied: int
    problems: tuple[str, ...]

    def count(self, state: str) -> int:
        return sum(1 for result in self.results if result.state == state)


# --- phase 7: music -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaggedFile:
    """A sound file named by the tag report."""

    file_id: int
    path: Path


@dataclass(frozen=True, slots=True)
class TagReportInfo:
    """What organizing music by its tags would stumble on. Nothing is changed.

    ``files`` is how many sound files were looked at. ``unread`` ones have no stored tags
    (``unavailable_reason`` says why when ffmpeg is missing) and ``untagged`` no artist, album
    and title: voice notes, mostly. Neither is in the four ``without`` lists, which are about
    music. ``spellings`` are names written in several ways, ``tracks`` albums whose track
    numbers have gaps or repeat.
    """

    files: int
    unread: tuple[TaggedFile, ...]
    untagged: tuple[TaggedFile, ...]
    without_title: tuple[TaggedFile, ...]
    without_artist: tuple[TaggedFile, ...]
    without_album: tuple[TaggedFile, ...]
    without_track: tuple[TaggedFile, ...]
    spellings: tuple[SpellingGroup, ...]
    tracks: tuple[TrackProblem, ...]
    unavailable_reason: str | None = None


TAG_FIX_REASONS = tuple(reason.value for reason in EditReason)
"""Why a tag fix is proposed: ``encoding``, the text was read in the wrong character set, or
``spelling``, other files write the same name another way (at least as many of them: where two
spellings are used equally often, the choice is a guess)."""


@dataclass(frozen=True, slots=True)
class TagFix:
    """New text proposed for some tags of one file.

    ``changes``, ``before`` and ``reasons`` have the same keys (artist, album, title,
    album_artist, genre); a reason is one of ``TAG_FIX_REASONS``.
    """

    file_id: int
    path: Path
    changes: Mapping[str, str]
    before: Mapping[str, str]
    reasons: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class TagFixPlanInfo:
    """The tag fixes that would be tried. Nothing has changed on disk.

    ``refused`` files are known already not to be changeable; a folder in it (without a file
    id) is read-only, so nothing in it was looked at. Others are refused only when
    they are tried, because then the copy is made and checked: ``unsupported`` for a tag
    written in an unusual way, ``tags_lost`` when something of an M4A or Ogg file
    would be lost. ``unavailable_reason`` says why nothing
    can be fixed now when ffmpeg is missing.
    """

    fixes: tuple[TagFix, ...]
    refused: tuple[OrganizeRefusal, ...]
    unavailable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TagFixInfo:
    """The outcome of fixing tags. ``undo`` brings the original files back, byte for byte.

    In ``results``, ``code`` and ``message`` say why a file was left as it was. ``stopped``
    says why the session ended early (a full disk) and ``not_reached`` how many files were
    then, or after a cancel (``state`` is ``cancelled``), not looked at.
    """

    session_id: int | None
    state: str
    results: tuple[ActionResult, ...]
    stopped: str | None
    not_reached: int
    problems: tuple[str, ...]

    def count(self, state: str) -> int:
        return sum(1 for result in self.results if result.state == state)


@dataclass(frozen=True, slots=True)
class ImportFile:
    """Where one new file of the source would be copied, and why it gets that name.

    The date fields and ``changes`` mean what they mean in ``OrganizeFile``.
    """

    source: Path
    destination: Path
    date: datetime
    date_source: str
    date_only: bool = False
    date_conflict: str | None = None
    changes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ImportKnown:
    """A source file that is not copied because its content is already there.

    ``code`` is ``in_library`` (``match`` is the library file, ``file_id`` its row) or
    ``in_source`` (``match`` is the source file copied instead).
    """

    source: Path
    code: str
    match: Path
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class ImportPlanInfo:
    """What an import would do. Nothing has changed on disk; the source is never changed."""

    source: Path
    target: Path
    template: str
    files: tuple[ImportFile, ...]
    known: tuple[ImportKnown, ...]
    refused: tuple[OrganizeRefusal, ...]


@dataclass(frozen=True, slots=True)
class ImportInfo:
    """The outcome of an import. Every imported file can be taken back with ``undo``.

    In ``results``, ``path`` is the source file, ``stored`` where its copy is and ``file_id``
    the copy's index row. ``stopped`` says why the import ended early (a full disk, a source
    that is gone); ``not_reached`` files were not looked at. Running it again continues.
    """

    session_id: int | None
    state: str
    results: tuple[ActionResult, ...]
    stopped: str | None
    not_reached: int
    problems: tuple[str, ...]

    def count(self, state: str) -> int:
        return sum(1 for result in self.results if result.state == state)


# --- phase 4: what the window needs ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class GroupCount:
    """How many groups of a kind there are, and when that kind was last searched.

    Groups and their space are those of the files that are there now. ``gone`` groups were found
    too, but are not shown: files of theirs were moved away, or a scan did not find them or
    found them changed. They are back when the files are, as they were.
    """

    kind: str
    groups: int
    reclaimable_bytes: int
    searched_at: str | None
    gone: int = 0


@dataclass(frozen=True, slots=True)
class DecisionTally:
    """What is decided about the groups of a kind.

    ``groups`` have a file to keep or to remove; ``files`` are to be removed and ``bytes`` is
    their size, each file at its own (similar pictures differ in size). Another name of a
    hard-linked file frees nothing, so it adds none.
    """

    groups: int
    files: int
    bytes: int


@dataclass(frozen=True, slots=True)
class CompanionInfo:
    """The other file of a phone pair (``match.pairs``), seen from one file.

    ``kind`` is ``live_photo`` or ``edited``; ``role`` is the other file's part: ``primary``
    (a Live Photo's still), ``motion`` (its movie), ``original`` or ``edited``.
    """

    file_id: int
    path: Path
    kind: str
    role: str


@dataclass(frozen=True, slots=True)
class FileDetails:
    """A file and what its reader found. Unknown values are None.

    For videos: ``duration`` in seconds, ``bitrate`` in bits a second (the whole file),
    ``fps``, ``video_codec``, ``audio_codec`` (None too for a video without sound) and
    ``rotation``, the clockwise degrees a player turns the picture (``width`` and ``height``
    are as shown, after it). ``companions`` are the files it makes one moment with: a Live
    Photo's other half, an edited copy or its original.

    For sound files: ``duration``, ``bitrate``, ``audio_codec`` and the fields from ``artist``
    on, as in ``MemberInfo``.
    """

    file_id: int
    path: Path
    size: int
    mtime: datetime
    media_type: str
    status: str
    root_id: int
    width: int | None = None
    height: int | None = None
    orientation: int | None = None
    taken_at: datetime | None = None
    taken_source: str | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    codec: str | None = None
    duration: float | None = None
    bitrate: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    rotation: int | None = None
    companions: tuple[CompanionInfo, ...] = ()
    artist: str | None = None
    album: str | None = None
    title: str | None = None
    track: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    lossless: bool | None = None
    has_cover: bool | None = None


@dataclass(frozen=True, slots=True)
class VideoInfo:
    """What a player needs to know about a video. Unknown values are None.

    ``width`` and ``height`` are as shown, after ``rotation`` (clockwise degrees).
    """

    duration: float | None
    width: int | None
    height: int | None
    fps: float | None
    rotation: int
    has_audio: bool


@dataclass(frozen=True, slots=True)
class AudioInfo:
    """What a player needs to know about a sound file. Unknown values are None."""

    duration: float | None
    codec: str | None
    sample_rate: int | None
    channels: int | None
    bitrate: int | None
    has_cover: bool


@dataclass(frozen=True, slots=True)
class Waveform:
    """The outline of a sound: ``duration`` in seconds, as decoded, and ``peaks``, the lowest
    and highest sample (-1 to 1) of each of equal parts of it."""

    duration: float
    peaks: tuple[tuple[float, float], ...]


@dataclass(frozen=True, slots=True)
class ImageData:
    """Upright RGB pixels: 3 bytes a pixel, rows from the top, no padding."""

    width: int
    height: int
    rgb: bytes


_JPEG_QUALITY = 85


def load_image(path: str | Path, max_side: int = 512) -> ImageData:
    """Decode a picture for showing it, reduced so its longer side is at most ``max_side``.

    For a video it is the poster frame, a little way in (``readers.video.poster_time``), and
    for a sound file its cover. Needs no library, so any thread may call it. Raises
    ``ReaderError`` when the file is not a picture, a video or a sound file, its optional
    library or ffmpeg is missing, it cannot be decoded, or it is a sound file without a cover
    (``kind`` is then ``no_picture``: the file itself is fine).
    """
    if max_side < 1:
        raise ValueError("max_side must be at least 1")
    file = Path(path)
    reader = reader_for(file)
    if reader is None or not hasattr(reader, "load_image"):
        raise ReaderError(f"{file.name} is not a picture MediaSift can show", kind="unsupported")
    if not reader.available():
        raise ReaderError(
            f"{file.name} needs an optional library that is not installed", kind="unavailable"
        )
    image = reader.load_image(file, max_side)
    if image.mode != "RGB":
        image = image.convert("RGB")
    return ImageData(image.width, image.height, image.tobytes())


def video_info(path: str | Path) -> VideoInfo:
    """Length, size as shown, frame rate and sound of a video, for a player.

    Needs no library, so any thread may call it. Raises ``ReaderError``: ``unsupported`` for
    a file that is not a video, ``unavailable`` when ffmpeg cannot be used, and the kinds of a
    file that cannot be read (``corrupt``, ``io``, ``timeout``).
    """
    file = _video_file(path)
    found = ffmpeg.probe(file)
    video = found.video
    if video is None:
        raise ReaderError(f"{file.name} has no video stream", kind="corrupt")
    return VideoInfo(
        duration=found.duration,
        width=video.display_width,
        height=video.display_height,
        fps=video.avg_frame_rate or video.real_frame_rate,
        rotation=video.rotation,
        has_audio=found.audio is not None,
    )


def load_video_frame(path: str | Path, at: float, max_side: int = 512) -> ImageData:
    """One upright picture of a video near ``at`` seconds, for a player.

    Reduced so its longer side is at most ``max_side``. ffmpeg seeks before decoding, which
    is fast and lands on the frame shown at or just after ``at``; past the end the first
    picture comes back. Needs no library, so any thread may call it. Raises ``ReaderError``
    as ``video_info`` does.
    """
    if max_side < 1:
        raise ValueError("max_side must be at least 1")
    if not math.isfinite(at) or at < 0:
        raise ValueError("at must be zero or more seconds")
    width, height, rgb = ffmpeg.frame_rgb(_video_file(path), at, max_side)
    return ImageData(width, height, rgb)


def load_jpeg(path: str | Path, max_side: int, at: float | None = None) -> bytes:
    """A reduced, upright picture of a file as a JPEG, for showing it on another device.

    What ``load_image`` gives, or ``load_video_frame`` with ``at``. The JPEG is made anew from
    the pixels alone, so nothing else of the file is in it: no place, date, camera or preview.
    Needs no library, so any thread may call it. Raises ``ReaderError`` as those two do.
    """
    image = load_image(path, max_side) if at is None else load_video_frame(path, at, max_side)
    target = io.BytesIO()
    pixels = Image.frombytes("RGB", (image.width, image.height), image.rgb)
    pixels.save(target, "JPEG", quality=_JPEG_QUALITY)
    return target.getvalue()


def audio_info(path: str | Path) -> AudioInfo:
    """Length, codec, sample rate and channels of a sound file, for a player.

    Needs no library, so any thread may call it. Raises ``ReaderError`` as ``video_info``
    does: ``unsupported`` for what is not a sound file, a video under a sound's name included.
    """
    file = _audio_file(path)
    reader = reader_for(file)
    assert reader is not None  # every audio extension has a reader
    meta = reader.read_metadata(file)
    facts = _sound_facts(meta)
    return AudioInfo(
        duration=_seconds(meta.duration_ms),
        codec=meta.codec,
        sample_rate=facts.sample_rate,
        channels=facts.channels,
        bitrate=meta.bitrate,
        has_cover=bool(facts.has_cover),
    )


def load_waveform(
    path: str | Path, points: int = 1000, *, cancelled: Callable[[], bool] | None = None
) -> Waveform:
    """The outline of a sound file in ``points`` equal parts, for drawing it.

    The whole file is decoded once, at a low rate and in constant memory: a second or two for
    each half hour, so call it off the window's thread; ``cancelled`` is asked while it runs
    and ends it with ``JobCancelled``. ``duration`` is what was decoded, more reliable than
    the length some files claim. Needs no library. Raises ``ReaderError`` as ``audio_info``.
    """
    if points < 1:
        raise ValueError("points must be at least 1")
    found = ffmpeg.peaks(_audio_file(path), points, cancelled=cancelled)
    return Waveform(found.duration, tuple(zip(found.lows, found.highs, strict=True)))


def open_pcm(
    path: str | Path, start: float = 0.0, rate: int = 44100, channels: int = 2
) -> Generator[bytes, None, None]:
    """The sound of a file from ``start`` seconds on, decoded while it is played.

    Yields signed 16-bit little-endian samples, ``channels`` interleaved at ``rate`` Hz, a
    tenth of a second at a time. Nothing runs before the first block is asked for; reading
    slowly only makes the decoder wait. Close the generator (or read it to the end) to end
    the decoder: do so when playing stops or jumps. From past the end nothing comes. Needs no
    library. Raises ``ReaderError`` as ``audio_info``: at once for a file that cannot be
    played, while reading for one that cannot be decoded.
    """
    if not math.isfinite(start) or start < 0:
        raise ValueError("start must be zero or more seconds")
    return ffmpeg.pcm(_audio_file(path), rate=rate, channels=channels, start=start)


def _video_file(path: str | Path) -> Path:
    """``path`` when it names a video and ffmpeg can be used, else the ``ReaderError``."""
    return _playable(path, VIDEO_EXTENSIONS, "a video")


def _audio_file(path: str | Path) -> Path:
    """``path`` when it names a sound file and ffmpeg can be used, else the ``ReaderError``."""
    return _playable(path, AUDIO_EXTENSIONS, "a sound file")


def _playable(path: str | Path, extensions: frozenset[str], what: str) -> Path:
    file = Path(path)
    if file.suffix.lower() not in extensions:
        raise ReaderError(f"{file.name} is not {what} MediaSift can play", kind="unsupported")
    problem = ffmpeg_problem()
    if problem is not None:
        raise ReaderError(f"{file.name} cannot be played: {problem}", kind="unavailable")
    return file


def ffmpeg_problem() -> str | None:
    """Why ffmpeg cannot be used, for people; None when it can. Never raises.

    ``[tools] ffmpeg`` and ``ffprobe`` in the library's ``config.toml`` choose the programs;
    by default they are looked for on PATH.
    """
    if ffmpeg.available():
        return None
    try:
        problem = ffmpeg.tools().problem
    except Exception as exc:  # noqa: BLE001 - only an explanation for people
        return str(exc) or "ffmpeg cannot be used"
    return problem or "ffmpeg cannot be used"


def installation_info(library: str | Path | None = None) -> Installation:
    """What this copy of MediaSift can do, and which library folder it would use.

    Reads the settings of that library and starts ffmpeg to ask for its version; nothing is
    created, opened or changed. Window and sound are not among the parts: only the window's own
    code knows them. A part that does not work is said in its ``state``, never raised.
    """
    folder = library_dir(library)
    parts = [
        installation.library_part(
            "heic",
            "HEIC pictures",
            heif.LIBRARIES,
            lambda lib: f"libheif {lib.libheif_version()}",
        ),
        installation.library_part(
            "raw",
            "RAW pictures",
            raw.LIBRARIES,
            lambda lib: "LibRaw " + ".".join(str(number) for number in lib.libraw_version),
        ),
    ]
    try:
        settings = load_settings(config_path(folder))
    except ConfigError as exc:
        settings = Settings()
        advice = "Correct the file, or remove it to go back to the defaults."
        parts.append(
            PartInfo("settings", "Settings", installation.BROKEN, detail=str(exc), advice=advice)
        )
    parts.extend(installation.tool_parts(settings.tools.ffmpeg, settings.tools.ffprobe))
    return installation.describe(folder, parts)


class Library:
    """An open library. Use it as a context manager; it holds the writer lock until closed."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self._db = db
        self.settings = settings
        self._logging = db.writable
        self.recovery = RecoveryInfo(0, ())

    @classmethod
    def open(
        cls,
        path: str | Path | None = None,
        *,
        write: bool = True,
        settings: Settings | None = None,
        on_upgrade: Callable[[], None] | None = None,
    ) -> Self:
        """Open the library in ``path``, or in the default place (see ``library_dir``).

        Settings come from the library's ``config.toml`` unless given; its ``[tools]`` choose
        the ffmpeg and ffprobe this process uses from now on. Writing creates the
        library when it is new and raises ``LibraryBusy`` when another process writes;
        reading needs an existing library and never waits for a writer.

        ``on_upgrade`` is called, on this thread, when the library was made by an older version
        and is about to be upgraded: that happens once and may take a minute for a large one.
        """
        folder = library_dir(path)
        chosen = settings if settings is not None else load_settings(config_path(folder))
        ffmpeg.configure(chosen.tools.ffmpeg, chosen.tools.ffprobe)
        storage.configure(chosen.jobs.profile)
        upgraded: list[float] = []

        def upgrading() -> None:
            upgraded.append(time.monotonic())
            if on_upgrade is not None:
                on_upgrade()

        db = Database.open(folder, write=write, on_upgrade=upgrading)
        try:
            if write:
                set_up_logging(folder)
            for started in upgraded:
                took = time.monotonic() - started
                log.info("upgraded the library of an older version in %.1f s", took)
            library = cls(db, chosen)
            if write:
                library.recovery = _recovery_info(recover(db))
            return library
        except BaseException:
            db.close()
            raise

    @property
    def directory(self) -> Path:
        return self._db.directory

    @property
    def writable(self) -> bool:
        return self._db.writable

    def close(self) -> None:
        """Release the library. Safe to call twice."""
        try:
            self._db.close()
        finally:
            if self._logging:
                self._logging = False
                close_logging()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _need_write(self) -> None:
        if not self._db.writable:
            raise LibraryError("the library is open for reading only")

    # --- roots ---

    def add_root(self, path: str | Path, read_only: bool = False, prefer_rank: int = 0) -> RootInfo:
        """Add a folder. A folder that contains, lies in, or is a known one is refused."""
        self._need_write()
        return _root_info(
            RootsRepo(self._db).add(path, read_only=read_only, prefer_rank=prefer_rank)
        )

    def file_dates(
        self, files: Iterable[str | Path], job: JobContext | None = None
    ) -> tuple[FileDate, ...]:
        """The date organizing would use for each scanned file, in the order given.

        Metadata these files lack is read first when the library is writable. A file outside
        the library's folders, or not scanned, gets a ``problem`` instead of a date.
        """
        roots = RootsRepo(self._db)
        files_repo = FilesRepo(self._db)
        found: dict[int, FileRecord] = {}
        order: list[tuple[Path, int | None, str | None]] = []
        for item in files:
            path = Path(item).absolute()
            root = roots.find_containing(path)
            if root is None:
                order.append((path, None, "not inside a folder of the library"))
                continue
            rel = path.relative_to(root.path) if path.is_relative_to(root.path) else None
            record = None if rel is None else files_repo.find_by_paths(root.id, [rel]).get(str(rel))
            if record is None or record.status is not FileStatus.PRESENT:
                order.append((path, None, "not scanned yet, or not a media file"))
                continue
            found[record.id] = record
            order.append((path, record.id, None))
        if found and self._db.writable:
            ensure_metadata(
                self._db,
                job or JobContext(),
                default_readers(),
                workers=self.settings.jobs.workers,
                only=set(found),
            )
        dated = {record.id: info for record, info in resolve_dates(self._db, found.values())}
        answers = []
        for path, file_id, problem in order:
            info = None if file_id is None else dated.get(file_id)
            if info is None:
                answers.append(FileDate(path, file_id, problem=problem or "no date"))
                continue
            answers.append(
                FileDate(
                    path,
                    file_id,
                    date=info.local,
                    date_source=info.source.value,
                    date_only=info.date_only,
                    date_conflict=_conflict_text(info.conflict),
                )
            )
        return tuple(answers)

    def find_root(self, path: str | Path) -> RootInfo | None:
        """The root that is exactly this folder, if there is one."""
        found = RootsRepo(self._db).find(path)
        return None if found is None else _root_info(found)

    def list_roots(self) -> tuple[RootInfo, ...]:
        """Every root, preferred ones first."""
        return tuple(_root_info(root) for root in RootsRepo(self._db).list())

    def disable_root(self, root_id: int) -> RootInfo:
        """Leave a root out of scans and matching. Its files stay in the index."""
        self._need_write()
        return _root_info(RootsRepo(self._db).set_enabled(root_id, False))

    def enable_root(self, root_id: int) -> RootInfo:
        self._need_write()
        return _root_info(RootsRepo(self._db).set_enabled(root_id, True))

    def set_root_volume(self, root_id: int) -> RootInfo:
        """Accept the volume now mounted at a root as the right one.

        A scan refuses a root whose volume changed, because an unplugged drive would look
        like every file was deleted. After a real change (a new disk, a reformat) the user
        says so here.
        """
        self._need_write()
        repo = RootsRepo(self._db)
        root = repo.get(root_id)
        volume = paths.volume_id(root.path)
        if not volume:
            raise LibraryError(
                f"the volume of {paths.display_path(root.path)} cannot be identified right now"
            )
        return _root_info(repo.set_volume_id(root_id, volume))

    # --- work ---

    def scan(
        self, roots: Iterable[int] | None = None, job: JobContext | None = None
    ) -> ScanSummary:
        """Scan the given roots (ids), or every enabled one.

        A cancelled scan returns normally with state ``cancelled``; what it indexed is kept.
        """
        self._need_write()
        repo = RootsRepo(self._db)
        chosen = None if roots is None else [repo.get(root_id) for root_id in roots]
        result = Scanner(self._db, self.settings).scan(chosen, job)
        return _scan_summary(result)

    def find_exact(self, job: JobContext | None = None) -> ExactSummary:
        """Hash what is needed and store the groups of identical files.

        Raises ``JobCancelled`` when stopped; the hashes made so far are kept.
        """
        self._need_write()
        matcher = ExactMatcher(self._db, workers=self.settings.jobs.workers)
        return _exact_summary(matcher.run(job or JobContext()))

    # --- near duplicates, bursts, keepers ---

    def find_similar(
        self, threshold: int | str | None = None, job: JobContext | None = None
    ) -> SimilarSummary:
        """Hash pictures where needed and store the groups of near-duplicates.

        ``threshold`` is 0 to 32 or "strict", "normal", "loose"; the setting by default.
        Raises ``JobCancelled`` when stopped; the hashes made so far are kept.
        """
        self._need_write()
        chosen = self.settings.similar.threshold if threshold is None else threshold
        matcher = SimilarImageMatcher(
            self._db, threshold=chosen, workers=self.settings.jobs.workers, reader_for=reader_for
        )
        result = matcher.run(job or JobContext())
        features = result.features
        return SimilarSummary(
            groups=result.groups,
            reclaimable_bytes=result.reclaimable_bytes,
            images=result.images,
            low_detail=result.low_detail,
            unreadable=features.issue_count,
            unavailable=features.unavailable,
        )

    def find_bursts(self, job: JobContext | None = None) -> BurstSummary:
        """Store groups of shots taken seconds apart. Nothing in them is ever removed by itself."""
        self._need_write()
        matcher = BurstMatcher(
            self._db,
            burst_seconds=self.settings.similar.burst_seconds,
            workers=self.settings.jobs.workers,
            reader_for=reader_for,
        )
        result = matcher.run(job or JobContext())
        return BurstSummary(result.groups, result.shots, result.dated)

    def find_videos(
        self, threshold: int | str | None = None, job: JobContext | None = None
    ) -> VideoSummary:
        """Decode videos where needed and store the groups of whole-video copies.

        ``threshold`` is 0 to 32 bits a sample or "strict", "normal", "loose";
        ``VIDEO_THRESHOLD`` by default. Without ffmpeg nothing is decoded and the summary says
        why (``unavailable_reason``): that is not an error. Raises ``JobCancelled`` when
        stopped; the signatures made so far are kept.
        """
        self._need_write()
        job = job or JobContext()
        try:
            matcher = SimilarVideoMatcher(
                self._db,
                threshold=VIDEO_THRESHOLD if threshold is None else threshold,
                workers=self.settings.jobs.workers,
            )
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        result = matcher.run(job)
        members = self._read_members(MatchKind.SIMILAR_VIDEO, job)
        return VideoSummary(
            groups=result.groups,
            reclaimable_bytes=result.reclaimable_bytes,
            videos=result.videos,
            low_detail=result.low_detail,
            sound_only=sum(1 for m in members if m.evidence.get("by") == "sound"),
            unreadable=result.signatures.issue_count,
            unavailable=result.signatures.unavailable,
            unavailable_reason=ffmpeg_problem(),
        )

    def find_clips(self, job: JobContext | None = None) -> ClipSummary:
        """Decode videos where needed and store the clips found inside longer videos.

        Each group is a long video and the clips of it, with their time ranges. Nothing in
        a clip group is removed automatically. Without ffmpeg nothing is decoded and the
        summary says why. Raises ``JobCancelled`` when stopped; the signatures made so far
        are kept.
        """
        self._need_write()
        job = job or JobContext()
        result = ClipMatcher(self._db, workers=self.settings.jobs.workers).run(job)
        self._read_members(MatchKind.VIDEO_CLIP, job)
        return ClipSummary(
            groups=result.groups,
            clips=result.clips,
            reclaimable_bytes=result.reclaimable_bytes,
            videos=result.videos,
            unreadable=result.features.issue_count,
            unavailable=result.features.unavailable,
            unavailable_reason=ffmpeg_problem(),
        )

    def find_audio(self, job: JobContext | None = None) -> AudioSummary:
        """Compare the sound files and store three kinds of group (``AUDIO_KINDS``).

        Copies of one recording whatever the format, near-exact copies of voice notes, and as
        a hint only, files whose tags name the same artist and title but whose sound does not
        tell them to be copies. Tags and sounds that were never read are read first. Without
        ffmpeg nothing is read or decoded and the summary says why: that is not an error.
        Raises ``JobCancelled`` when stopped; what was read so far is kept.
        """
        self._need_write()
        job = job or JobContext()
        workers = self.settings.jobs.workers
        self._read_music(job)
        # One search for both matchers, and one answer about which files are voice notes.
        finder = SoundFinder(self._db)
        channels = self._channels()
        audio = SimilarAudioMatcher(
            self._db, channels=channels, workers=workers, finder=finder
        ).run(job)
        voice = VoiceNoteMatcher(self._db, channels=channels, workers=workers, finder=finder).run(
            job
        )
        # Last, because a hint about files that are in a stronger group already is left out.
        hints = TagHintMatcher(self._db).run(job)
        return AudioSummary(
            groups=audio.groups,
            voice_groups=voice.groups,
            tag_groups=hints.groups,
            reclaimable_bytes=audio.reclaimable_bytes + voice.reclaimable_bytes,
            files=audio.files,
            silent=audio.silent,
            short=audio.short,
            voice_notes=audio.voice_notes,
            tagged=hints.tagged,
            unreadable=audio.fingerprints.issue_count,
            unavailable=audio.fingerprints.unavailable,
            unavailable_reason=ffmpeg_problem(),
        )

    def _read_music(self, job: JobContext) -> None:
        """Read the tags of every sound file that lacks them; nothing without ffmpeg."""
        ensure_metadata(
            self._db, job, _readers_of(AUDIO_EXTENSIONS), workers=self.settings.jobs.workers
        )

    def _channels(self) -> dict[int, int]:
        """The number of channels of each present sound file, where it is known."""
        ids = [
            record.id for record in FilesRepo(self._db).iter_present(media_types=[MediaType.AUDIO])
        ]
        stored = MetadataRepo(self._db).get_many(ids)
        found = {file_id: _whole(meta.extra.get("channels")) for file_id, meta in stored.items()}
        return {file_id: count for file_id, count in found.items() if count is not None}

    def _ids(self, kind: MatchKind) -> Iterator[list[int]]:
        """The file ids of each stored group of ``kind``."""
        for group in MatchesRepo(self._db).iter_groups(kind):
            yield [member.file_id for member in group.members]

    def _read_members(self, kind: MatchKind, job: JobContext) -> list[MatchMember]:
        """The members of the stored groups of ``kind``, with their metadata read.

        Length, size, bit rate, codecs and tags are what people compare videos and sound files
        by, and what the keeper rules read; reading them here, once, saves every later view a
        probe.
        """
        members = [m for group in MatchesRepo(self._db).iter_groups(kind) for m in group.members]
        if members and ffmpeg.available():
            ensure_metadata(
                self._db,
                job,
                _readers_of(VIDEO_EXTENSIONS | AUDIO_EXTENSIONS),
                workers=self.settings.jobs.workers,
                only={m.file_id for m in members},
            )
        return members

    def suggest(self, kind: str = EXACT, job: JobContext | None = None) -> SuggestInfo:
        """Suggest a file to keep in every group of ``kind``, with the reason.

        Writes automatic decisions only: the user's own are never changed. Bursts, clips,
        video copies confirmed only by their sound and groups of ``AUDIO_TAGS`` are left
        undecided, never removed. So is a sound file that holds more of the recording than the
        kept one, or that only nearly sounds the same.
        """
        self._need_write()
        match_kind = _kind(kind)
        # First, so that a damaged rules.json stops this before anything is measured.
        engine = self._rules(match_kind).engine()
        job = job or JobContext()
        self._measure(match_kind, job)
        summary = suggest_keepers(self._db, match_kind, job, engine=engine)
        return SuggestInfo(
            kind,
            summary.groups,
            summary.skipped,
            summary.keep,
            summary.remove,
            summary.undecided,
        )

    def _measure(self, match_kind: MatchKind, job: JobContext) -> None:
        """Read and measure, once, what the keeper rules compare in the groups of a kind."""
        if match_kind.value in (SIMILAR_VIDEO, VIDEO_CLIP, *AUDIO_KINDS):
            self._read_members(match_kind, job)
            workers = self.settings.jobs.workers
            if match_kind is MatchKind.SIMILAR_VIDEO:
                ensure_detail_features(self._db, job, self._ids(match_kind), workers=workers)
            elif match_kind is MatchKind.SIMILAR_AUDIO:
                ensure_sound_quality(self._db, job, self._ids(match_kind), workers=workers)
        elif match_kind is not MatchKind.EXACT:
            ids = {
                member.file_id
                for group in MatchesRepo(self._db).iter_groups(match_kind)
                for member in group.members
            }
            ensure_quality_features(
                self._db, job, sorted(ids), reader_for, workers=self.settings.jobs.workers
            )

    # --- the rules that suggest ---

    def _rule_store(self) -> RuleStore:
        return RuleStore(self.directory, built_in_engine)

    def _rules(self, kind: MatchKind, *, built_in: bool = False) -> RuleSet:
        """The rules in force; ``built_in`` leaves out what the user changed, unread."""
        stored = None if built_in else self._rule_store().load().get(kind)
        return RuleSet(kind, built_in_engine, self.settings.keeper, stored)

    def keeper_rules(self, kind: str = EXACT) -> RuleSetInfo:
        """The rules that suggest a file to keep in groups of ``kind``, in the order in force.

        Raises ``ConfigError`` when ``rules.json`` cannot be used, as ``suggest`` does.
        """
        return self._rules(_kind(kind)).info()

    def set_keeper_rules(
        self, kind: str, changes: RuleChanges, *, from_built_in: bool = False
    ) -> RuleSetInfo:
        """Change the rules of ``kind``: all of ``changes``, or nothing and a ``ConfigError``.

        What ``changes`` does not mention stays as it is, or goes back to the built-in rules with
        ``from_built_in``. No decision changes by this: ``suggest`` has to be run again.
        """
        self._need_write()
        match_kind = _kind(kind)
        store = self._rule_store()
        sets = store.load(without=match_kind if from_built_in else None)
        wanted = RuleSet(
            match_kind, built_in_engine, self.settings.keeper, sets.get(match_kind)
        ).changed_by(changes)
        store.save({**sets, match_kind: wanted.changes})
        return wanted.info()

    def reset_keeper_rules(self, kind: str | None = None) -> None:
        """Go back to the built-in rules, for one kind of group or for all.

        For all it also helps when ``rules.json`` is damaged (a copy of it is kept), but never
        writes over one from a newer version. ``config.toml`` is not touched.
        """
        self._need_write()
        self._rule_store().reset(None if kind is None else _kind(kind))

    def preview_keeper_rules(
        self,
        kind: str,
        changes: RuleChanges | None = None,
        job: JobContext | None = None,
        *,
        from_built_in: bool = False,
    ) -> RulePreview:
        """What ``suggest`` would change if ``changes`` were set. Nothing is decided or saved.

        ``changes`` and ``from_built_in`` mean what they mean in ``set_keeper_rules``; without
        changes it says what running ``suggest`` again would do. Files not measured yet are
        measured first, as ``suggest`` does, which can take long: ``job`` shows the progress and
        can cancel it. What was measured is kept for the next time.
        """
        self._need_write()
        match_kind = _kind(kind)
        rules = self._rules(match_kind, built_in=from_built_in)
        engine = rules.changed_by(changes or RuleChanges()).engine()
        job = job or JobContext()
        self._measure(match_kind, job)
        return preview(self._db, match_kind, engine, job)

    def explain_group(self, group_id: int) -> tuple[FileExplanation, ...]:
        """Every file of a group with what the rules in force say about it.

        Decisions and their reasons are the stored ones. Only what is already measured is used.
        Raises ``LibraryError`` for an unknown group.
        """
        group = MatchesRepo(self._db).get_group(group_id)
        return explain(self._db, group, self._rules(group.kind).engine())

    # --- decisions ---

    def decide(self, group_id: int, file_id: int, choice: str, reason: str = "") -> None:
        """Record the user's decision about one file of a group. It wins over suggestions."""
        self._need_write()
        if choice not in CHOICES:
            raise ConfigError(f"a decision is one of {', '.join(CHOICES)}, not {choice!r}")
        self._need_members(group_id, [file_id])
        decision = Decision(group_id, file_id, Choice(choice), DecisionSource.USER, reason)
        MatchesRepo(self._db).set_decisions([decision])

    def decide_many(self, group_id: int, choices: Mapping[int, str], reason: str = "") -> GroupInfo:
        """Record the user's decisions about several files of a group at once.

        All or nothing: an unknown choice or a file outside the group changes nothing.
        Returns the group as it is now.
        """
        self._need_write()
        for choice in choices.values():
            if choice not in CHOICES:
                raise ConfigError(f"a decision is one of {', '.join(CHOICES)}, not {choice!r}")
        self._need_members(group_id, choices)
        MatchesRepo(self._db).set_decisions(
            Decision(group_id, file_id, Choice(choice), DecisionSource.USER, reason)
            for file_id, choice in choices.items()
        )
        return self.group(group_id)

    def _need_members(self, group_id: int, file_ids: Iterable[int]) -> None:
        """``LibraryError`` unless the group is shown and holds these files now."""
        group = MatchesRepo(self._db).get_group(group_id)
        if not {member.file_id for member in group.members}.issuperset(file_ids):
            raise LibraryError("a decision is about a file that is not in the group")

    def restore_decisions(self, earlier: GroupInfo) -> GroupInfo:
        """Put a group's decisions back exactly as ``earlier`` shows them, suggestions too.

        This is how the window undoes a decision. Members without a decision in ``earlier``
        end up without one. What is stored about files that are gone, or are as ``earlier``
        shows them, is not touched. Returns the group as it is now; ``LibraryError`` when it is
        not shown now.
        """
        self._need_write()
        with self._db.transaction():
            # The user's own first. A suggestion for a kept file that is gone counts again while
            # the user keeps another copy, and is out of the way once that is taken back.
            self._put_back(earlier, only=DecisionSource.USER.value)
            self._put_back(earlier)
        return self.group(earlier.id)

    def _put_back(self, earlier: GroupInfo, only: str | None = None) -> None:
        """Give the files that are decided otherwise now (``only`` by whom) the decisions that
        ``earlier`` shows."""
        repo = MatchesRepo(self._db)
        now = {member.file_id: member for member in self.group(earlier.id).members}
        changed = [
            member
            for member in earlier.members
            if (found := now.get(member.file_id)) is not None
            and _decision_of(member) != _decision_of(found)
            and only in (None, found.decided_by)
        ]
        for member in changed:
            repo.clear_decisions(group_id=earlier.id, file_id=member.file_id)
        repo.set_decisions(
            Decision(
                earlier.id,
                member.file_id,
                Choice(member.decision),
                DecisionSource(member.decided_by or DecisionSource.USER.value),
                member.reason,
            )
            for member in changed
            if member.decision is not None
        )

    def forget_decisions(self, group_id: int) -> int:
        """Forget the user's decisions about a group, so that suggestions apply again.

        Those about files that are gone stay, as nobody can see them now.
        """
        self._need_write()
        repo = MatchesRepo(self._db)
        with self._db.transaction():
            return sum(
                repo.clear_decisions(
                    group_id=group_id, file_id=member.file_id, source=DecisionSource.USER
                )
                for shown in repo.shown([group_id])
                for member in repo.get_group(shown).members
            )

    # --- acting on files ---

    def plan(
        self,
        kind: str = EXACT,
        group_ids: Iterable[int] | None = None,
        backend: str | None = None,
        job: JobContext | None = None,
    ) -> PlanInfo:
        """What applying the decisions would do (a dry run). Nothing changes on disk."""
        return _plan_info(self._build_plan(kind, group_ids, backend, job))

    def apply(
        self,
        kind: str = EXACT,
        group_ids: Iterable[int] | None = None,
        backend: str | None = None,
        job: JobContext | None = None,
    ) -> tuple[PlanInfo, ApplyInfo]:
        """Move the files decided "remove" to the quarantine or the Recycle Bin / Trash.

        Every file is checked again right before it moves; a file that changed since the scan
        is left alone. Everything is logged first and can be undone.
        """
        self._need_write()
        job = job or JobContext()
        plan = self._build_plan(kind, group_ids, backend, job)
        report = execute(self._db, plan, job)
        return _plan_info(plan), _apply_info(report)

    def undo(self, session_id: int | None = None, job: JobContext | None = None) -> UndoInfo:
        """Undo a removal, organize, import or tag session, the latest one by default.

        Removed files come back; organized files go back where they were, and a copy made on
        another volume goes to that root's quarantine once its original is back. Imported
        files go to their root's quarantine; the source is not needed or touched. A file whose
        tags were fixed goes to the quarantine too, and its original comes back. Never
        overwrites: a file whose place is taken comes back beside it.
        """
        self._need_write()
        info = _undo_info(undo_session(self._db, session_id, job or JobContext()))
        undone = OpLogRepo(self._db).get_session(info.undone_session)
        return replace(info, undone_kind=undone.kind.value)

    # --- organizing ---

    def organize_plan(
        self,
        target: str | Path,
        template: str = ORGANIZE_TEMPLATE,
        roots: Iterable[int] | None = None,
        media_types: Iterable[str] | None = None,
        job: JobContext | None = None,
    ) -> OrganizePlanInfo:
        """Where the files of ``roots`` (every enabled one by default) would go: a dry run.

        ``target`` must be inside an enabled root that is not read-only; ``template`` is a
        name template such as ``{year}/{month:02}/{name}{ext}``. Nothing changes on disk.
        Raises ``SafetyError`` for a target that cannot be used and ``ConfigError`` for a
        bad template or media type.
        """
        return _organize_plan_info(self._organize_plan(target, template, roots, media_types, job))

    def organize(
        self,
        target: str | Path,
        template: str = ORGANIZE_TEMPLATE,
        roots: Iterable[int] | None = None,
        media_types: Iterable[str] | None = None,
        job: JobContext | None = None,
    ) -> tuple[OrganizePlanInfo, OrganizeInfo]:
        """Move the files to the places ``organize_plan`` shows.

        Every file is checked again right before it moves; one that changed since the scan
        is left alone. Nothing is overwritten or deleted, everything is logged first and can
        be undone with ``undo``.
        """
        self._need_write()
        job = job or JobContext()
        plan = self._organize_plan(target, template, roots, media_types, job)
        return _organize_plan_info(plan), self._move(plan, job)

    def _move(self, plan: OrganizePlan, job: JobContext, **facts: object) -> OrganizeInfo:
        """Carry out a plan. ``facts`` go into the session's summary, for the history."""
        items = [
            MoveItem(planned.file, planned.destination, plan.target_root.id)
            for planned in plan.moves
        ]
        summary = {"target": str(plan.target), "template": plan.template, **facts}
        return _organize_info(move_files(self._db, items, job, summary=summary))

    def _organize_plan(
        self,
        target: str | Path,
        template: str,
        roots: Iterable[int] | None,
        media_types: Iterable[str] | None,
        job: JobContext | None,
    ) -> OrganizePlan:
        types = None if media_types is None else {_media_type(name) for name in media_types}
        job = job or JobContext()
        if self._db.writable:
            # Dates come from EXIF first: read what was never read, or the plan would date
            # pictures by their names and modified times without saying why.
            ensure_metadata(self._db, job, default_readers(), workers=self.settings.jobs.workers)
        return organize_plan(
            self._db,
            target,
            template,
            root_ids=None if roots is None else list(roots),
            media_types=types,
            job=job,
        )

    # --- music ---

    def music_plan(
        self,
        target: str | Path,
        template: str = MUSIC_TEMPLATE,
        roots: Iterable[int] | None = None,
        include_untagged: bool = False,
        job: JobContext | None = None,
    ) -> OrganizePlanInfo:
        """Where the sound files of ``roots`` would go by their tags: a dry run.

        As ``organize_plan``, for music: the template knows ``{artist}``, ``{albumartist}``,
        ``{album}``, ``{title}``, ``{track}``, ``{disc}`` and ``{genre}``. Files without an
        artist, album and title (voice notes, recordings) are refused as ``untagged`` unless
        ``include_untagged``, and files whose tags were never read as ``tags_unread``.
        ``leftovers`` names the folders where covers, lyrics or playlists would stay behind.
        """
        plan = self._music_plan(target, template, roots, include_untagged, job)
        return _music_plan_info(plan)

    def organize_music(
        self,
        target: str | Path,
        template: str = MUSIC_TEMPLATE,
        roots: Iterable[int] | None = None,
        include_untagged: bool = False,
        job: JobContext | None = None,
    ) -> tuple[OrganizePlanInfo, OrganizeInfo]:
        """Move the sound files to the places ``music_plan`` shows, exactly as ``organize``
        does: checked again, logged first, nothing overwritten, and ``undo`` brings them back.

        The session is in the history as ``organize``, with ``music`` true in its summary.
        """
        self._need_write()
        job = job or JobContext()
        plan = self._music_plan(target, template, roots, include_untagged, job)
        info = _music_plan_info(plan)  # before the move: it lists what is beside the songs now
        return info, self._move(plan, job, music=True)

    def _music_plan(
        self,
        target: str | Path,
        template: str,
        roots: Iterable[int] | None,
        include_untagged: bool,
        job: JobContext | None,
    ) -> OrganizePlan:
        job = job or JobContext()
        if self._db.writable:
            self._read_music(job)
        return music_plan(
            self._db,
            target,
            template,
            root_ids=None if roots is None else list(roots),
            include_untagged=include_untagged,
            job=job,
        )

    def tag_report(
        self, roots: Iterable[int] | None = None, job: JobContext | None = None
    ) -> TagReportInfo:
        """What is missing or uneven in the tags of the sound files of ``roots``.

        Every enabled root by default. Tags that were never read are read first when the
        library is writable. Nothing is changed.
        """
        job = job or JobContext()
        if self._db.writable:
            self._read_music(job)
        found = tag_report(self._db, root_ids=None if roots is None else list(roots), job=job)
        return _tag_report_info(found)

    def tag_fix_plan(
        self,
        roots: Iterable[int] | None = None,
        only: str | None = None,
        files: Iterable[int] | None = None,
        job: JobContext | None = None,
    ) -> TagFixPlanInfo:
        """Fixes for tags that have one sure or likely answer: a dry run.

        Text read in the wrong character set, and names that other files write another way
        (see ``TAG_FIX_REASONS``). ``only`` is one of these reasons; ``files`` picks files by
        id, and one without a proposal is a ``ConfigError``. Give the ``changes`` of the fixes
        you want to ``fix_tags``.
        """
        if only is not None and only not in TAG_FIX_REASONS:
            raise ConfigError(f"a reason is one of {', '.join(TAG_FIX_REASONS)}, not {only!r}")
        job = job or JobContext()
        if self._db.writable:
            self._read_music(job)
        root_ids = None if roots is None else list(roots)
        found = propose_tag_edits(self._db, root_ids=root_ids, job=job)
        fixes = [fix for proposal in found if (fix := _tag_fix(proposal, only)) is not None]
        if files is not None:
            fixes = _picked(fixes, set(files))
        plan = plan_retag(self._db, [TagEdit(fix.file_id, fix.changes) for fix in fixes])
        possible = {planned.file.id for planned in plan.edits}
        by_id = {fix.file_id: fix.path for fix in fixes}
        folders = _untouched_roots(self._db, root_ids) if files is None else []
        return TagFixPlanInfo(
            tuple(fix for fix in fixes if fix.file_id in possible),
            (
                *folders,
                *(
                    OrganizeRefusal(by_id[r.file_id], r.code, r.message, r.file_id)
                    for r in plan.refused
                ),
            ),
            ffmpeg_problem(),
        )

    def fix_tags(
        self, edits: Mapping[int, Mapping[str, str | None]], job: JobContext | None = None
    ) -> TagFixInfo:
        """Write new tags: for each file id, the new text of each tag (None removes it).

        Exactly these edits, whether or not they were proposed. The original is never written
        to: a copy with the new tags is made and checked, sound, covers and every other tag
        included, and takes its place, while the original goes to the quarantine of its root.
        A file whose copy is not faithful is left as it was, with the reason. Logged first;
        ``undo`` brings the originals back. Raises ``ReaderError`` (``unavailable``) without
        ffmpeg, before anything is done.
        """
        self._need_write()
        chosen = [TagEdit(file_id, dict(changes)) for file_id, changes in edits.items()]
        return _tag_fix_info(retag_files(self._db, chosen, job or JobContext()))

    # --- import ---

    def import_plan(
        self,
        source: str | Path,
        target: str | Path,
        template: str = ORGANIZE_TEMPLATE,
        media_types: Iterable[str] | None = None,
        job: JobContext | None = None,
    ) -> ImportPlanInfo:
        """What importing the new media files of ``source`` into ``target`` would do: a dry run.

        ``source`` is any folder outside the library (a card, a phone mounted as a drive);
        files whose content is already in the library, or earlier in the source, are listed
        as known and not copied. ``target`` and ``template`` are as for ``organize_plan``.
        Nothing changes on disk. Raises ``SafetyError`` for a source in the library or a
        target that cannot be used, ``ConfigError`` for a bad template or media type.
        """
        return _import_plan_info(self._import_plan(source, target, template, media_types, job))

    def import_files(
        self,
        source: str | Path,
        target: str | Path,
        template: str = ORGANIZE_TEMPLATE,
        media_types: Iterable[str] | None = None,
        job: JobContext | None = None,
    ) -> tuple[ImportPlanInfo, ImportInfo]:
        """Copy the new files of ``source`` to the places ``import_plan`` shows.

        The source is only read. Each copy is verified, logged first, never overwrites, and
        is indexed with its hash, so running the import again (after a cancel, a crash or an
        unplugged card) copies only what is left. ``undo`` takes the copies back.
        """
        self._need_write()
        job = job or JobContext()
        plan = self._import_plan(source, target, template, media_types, job)
        items = [
            ImportItem(
                planned.file.path,
                planned.destination,
                plan.target_root.id,
                planned.file.signature,
                planned.file.full_hash,
            )
            for planned in plan.files
        ]
        summary = {
            "source": str(plan.source),
            "target": str(plan.target),
            "template": plan.template,
        }
        report = import_files(self._db, items, job, source=plan.source, summary=summary)
        return _import_plan_info(plan), _import_info(report)

    def _import_plan(
        self,
        source: str | Path,
        target: str | Path,
        template: str,
        media_types: Iterable[str] | None,
        job: JobContext | None,
    ) -> ImportPlan:
        types = None if media_types is None else {_media_type(name) for name in media_types}
        return import_plan(
            self._db,
            source,
            target,
            template,
            readers=default_readers(),
            settings=self.settings.scan,
            media_types=types,
            job=job or JobContext(),
            workers=self.settings.jobs.workers,
        )

    def history(self, limit: int = 20) -> tuple[SessionInfo, ...]:
        """Removal, organize, import, tag and undo sessions, newest first."""
        sessions = OpLogRepo(self._db).list_sessions(limit=limit)
        return tuple(_session_info(session) for session in sessions)

    def _build_plan(
        self,
        kind: str,
        group_ids: Iterable[int] | None,
        backend: str | None,
        job: JobContext | None,
    ) -> ActionPlan:
        if backend is not None and backend not in BACKENDS:
            raise ConfigError(f"the place for removed files is one of {', '.join(BACKENDS)}")
        name = None if backend is None else for_backend(backend)
        return build_plan(
            self._db,
            kind=_kind(kind),
            group_ids=None if group_ids is None else list(group_ids),
            backend_name=name,
            settings=self.settings,
            job=job,
        )

    # --- reading ---

    def list_groups(
        self, kind: str = EXACT, limit: int = 100, after: PageCursor | None = None
    ) -> GroupPage:
        """A page of groups, the ones that free most first.

        Here and everywhere else a file that is not there now, or whose size or time is not
        that of the file that was compared, is not shown, nor a group that too few files are
        left of. Nothing about them is forgotten: they are back, with their decisions, when
        ``undo`` or a scan brings the files back as they were.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        cursor = None if after is None else GroupCursor(after.reclaimable_bytes, after.group_id)
        rows = MatchesRepo(self._db).list_groups(MatchKind(kind), limit=limit + 1, after=cursor)
        page = rows[:limit]
        more = len(rows) > limit
        groups = self._group_infos(page)
        last = groups[-1] if groups else None
        nxt = PageCursor(last.reclaimable_bytes, last.id) if more and last else None
        return GroupPage(tuple(groups), nxt)

    def iter_groups(self, kind: str = EXACT) -> Iterator[GroupInfo]:
        """Every group in the order of ``list_groups``, a page at a time."""
        after: PageCursor | None = None
        while True:
            page = self.list_groups(kind, limit=500, after=after)
            yield from page.groups
            if page.next is None:
                return
            after = page.next

    def group(self, group_id: int) -> GroupInfo:
        """One group with its members and decisions. Raises ``LibraryError`` for a number that
        is not known, and for a group that is not shown now."""
        return self._group_infos([MatchesRepo(self._db).get_group(group_id)])[0]

    def group_member(self, group_id: int, file_id: int) -> MemberInfo:
        """One file of a group. Raises ``LibraryError`` when the group or the file is not there.

        Cheaper than ``group`` for one file of many: the others are not looked up.
        """
        group = MatchesRepo(self._db).get_group(group_id)
        only = replace(group, members=tuple(m for m in group.members if m.file_id == file_id))
        members = self._group_infos([only])[0].members
        if not members:
            raise LibraryError(f"file {file_id} is not in group {group_id}")
        return members[0]

    def count_groups(self, kind: str = EXACT) -> GroupCount:
        """The number of groups of ``kind`` and the space they could free now."""
        matches, match_kind = MatchesRepo(self._db), _kind(kind)
        groups, reclaimable = matches.count_groups(match_kind)
        run = matches.latest_run(match_kind)
        searched_at = None if run is None else run.created_at
        return GroupCount(kind, groups, reclaimable, searched_at, matches.count_gone(match_kind))

    def decision_tally(self, kind: str = EXACT) -> DecisionTally:
        """How far the decisions about the groups of ``kind`` go, the suggested ones included."""
        return DecisionTally(*MatchesRepo(self._db).tally(_kind(kind)))

    def file_details(self, file_id: int) -> FileDetails:
        """A file and its stored metadata. Raises ``LibraryError`` for an unknown id."""
        record = FilesRepo(self._db).get(file_id)
        meta = MetadataRepo(self._db).get(file_id)
        base = FileDetails(
            file_id=file_id,
            path=record.path,
            size=record.signature.size,
            mtime=_mtime(record.signature.mtime_ns),
            media_type=record.media_type.value,
            status=record.status.value,
            root_id=record.root_id,
        )
        base = replace(base, companions=self._companions(file_id))
        if meta is None:
            return base
        found = replace(
            base,
            width=meta.width,
            height=meta.height,
            orientation=meta.orientation,
            taken_at=meta.taken_at,
            taken_source=meta.taken_source,
            camera_make=meta.camera_make,
            camera_model=meta.camera_model,
            gps_lat=meta.gps_lat,
            gps_lon=meta.gps_lon,
            codec=meta.codec,
        )
        if record.media_type is MediaType.AUDIO:
            facts = _sound_facts(meta)
            return replace(
                found,
                duration=_seconds(meta.duration_ms),
                bitrate=meta.bitrate,
                audio_codec=meta.codec,
                artist=meta.artist,
                album=meta.album,
                title=meta.title,
                track=meta.track,
                sample_rate=facts.sample_rate,
                channels=facts.channels,
                lossless=facts.lossless,
                has_cover=facts.has_cover,
            )
        if record.media_type is not MediaType.VIDEO:
            return found
        extra = meta.extra
        return replace(
            found,
            duration=_seconds(meta.duration_ms),
            bitrate=meta.bitrate,
            fps=json_number(extra.get("fps")),
            video_codec=meta.codec,
            audio_codec=_text(extra.get("audio_codec")),
            rotation=_whole(extra.get("rotation")),
        )

    def _companions(self, file_id: int) -> tuple[CompanionInfo, ...]:
        """The other halves of the phone pairs this file belongs to, found by name."""
        found = companions(self._db, [file_id]).get(file_id, ())
        records = FilesRepo(self._db).get_many(c.file_id for c in found)
        return tuple(
            CompanionInfo(c.file_id, records[c.file_id].path, c.kind.value, c.role.value)
            for c in found
            if c.file_id in records
        )

    def stats(self) -> LibraryStats:
        """Counts for the enabled roots, the last scan and the stored groups.

        ``skipped`` says which present files cannot be read now, and why.
        """
        scans = ScansRepo(self._db)
        latest = scans.latest()
        matches = MatchesRepo(self._db)
        groups, reclaimable = matches.count_groups(MatchKind.EXACT)
        run = matches.latest_run(MatchKind.EXACT)
        issues = sum(scans.issue_counts(latest.id).values()) if latest else 0
        files = tuple(
            TypeStat(s.media_type.value, s.status.value, s.count, s.bytes)
            for s in FilesRepo(self._db).stats()
        )
        return LibraryStats(
            directory=self.directory,
            files=files,
            roots=self.list_roots(),
            last_scan=None if latest is None else _scan_info(latest),
            issue_count=issues,
            groups=groups,
            reclaimable_bytes=reclaimable,
            exact_run_at=None if run is None else run.created_at,
            skipped=_skipped(files),
        )

    def issues(self, scan_id: int | None = None, limit: int = 1000) -> tuple[IssueInfo, ...]:
        """Problems of a scan, the latest by default, in the order they were met."""
        scans = ScansRepo(self._db)
        if scan_id is None:
            latest = scans.latest()
            if latest is None:
                return ()
            scan_id = latest.id
        found = scans.issues(scan_id, limit=limit)
        return tuple(IssueInfo(Path(i.path), i.kind, i.message) for i in found)

    # --- reports ---

    def export_report(
        self,
        *,
        csv: Path | str | None = None,
        html: Path | str | None = None,
        kind: str = EXACT,
    ) -> ReportSummary:
        """Write the stored groups of ``kind`` to a CSV file, an HTML page, or both.

        Raises ``LibraryError`` when that kind was never searched: an empty report would
        wrongly say that there are none.
        """
        if csv is None and html is None:
            raise ValueError("give a CSV file, an HTML file or both")
        if MatchesRepo(self._db).latest_run(_kind(kind)) is None:
            command = _SEARCH_COMMANDS[kind]
            raise LibraryError(
                f"these groups were not searched yet; run `mediasift {command}` first"
            )
        groups, reclaimable = MatchesRepo(self._db).count_groups(_kind(kind))
        csv_path = None if csv is None else Path(csv)
        html_path = None if html is None else Path(html)
        files = 0
        try:
            if csv_path is not None:
                files = write_csv(csv_path, self._report_groups(kind))
            if html_path is not None:
                write_html(html_path, self._report_groups(kind))
        except FileExistsError as exc:
            raise SafetyError(
                f"{exc.filename} already exists; MediaSift never overwrites a file, "
                "so choose another name",
                code="target_exists",
            ) from exc
        except OSError as exc:
            raise ActionError(f"cannot write the report: {exc}") from exc
        return ReportSummary(groups, files, reclaimable, csv_path, html_path)

    def _report_groups(self, kind: str = EXACT) -> Iterator[ReportGroup]:
        for number, group in enumerate(self.iter_groups(kind), start=1):
            by_id = {m.file_id: m for m in group.members}
            members = tuple(
                ReportMember(
                    path=paths.display_path(m.path),
                    size=m.size,
                    modified=m.mtime.isoformat(timespec="seconds"),
                    media_type=m.media_type,
                    hardlink_of=_owner_path(by_id, m),
                    role=_role(group.kind, m),
                    duration=m.duration,
                    clip_start=None if m.clip_range is None else m.clip_range[0],
                    clip_end=None if m.clip_range is None else m.clip_range[1],
                    artist=m.artist or "",
                    album=m.album or "",
                    title=m.title or "",
                    audio_codec=m.audio_codec or "",
                    bitrate=m.bitrate if group.kind in AUDIO_KINDS else None,
                    note=m.match_note if group.kind in AUDIO_KINDS else "",
                )
                for m in group.members
            )
            yield ReportGroup(number, group.kind, group.size, group.reclaimable_bytes, members)

    # --- conversion ---

    def _group_infos(self, groups: list[MatchGroup]) -> list[GroupInfo]:
        ids = {member.file_id for group in groups for member in group.members}
        records = FilesRepo(self._db).get_many(ids)
        metadata = MetadataRepo(self._db).get_many(ids) if ids else {}
        decisions = MatchesRepo(self._db).decisions_many(group.id for group in groups)
        return [
            _group_info(group, records, decisions.get(group.id, {}), metadata) for group in groups
        ]


def choices_to_keep_only(group: GroupInfo, file_id: int) -> dict[int, str]:
    """The decisions that keep one file of a group and remove all the others."""
    return {m.file_id: ("keep" if m.file_id == file_id else "remove") for m in group.members}


def leaves_nothing(group: GroupInfo, choices: Mapping[int, str]) -> bool:
    """True when every member of ``group`` would be "remove" after ``choices``.

    Interfaces refuse such a decision at once, rather than let the plan leave the group out.
    """
    after = [choices.get(m.file_id, m.decision) for m in group.members]
    return bool(after) and all(choice == "remove" for choice in after)


def _decision_of(member: MemberInfo) -> tuple[str | None, str | None, str]:
    return member.decision, member.decided_by, member.reason


def _owner_path(by_id: Mapping[int, MemberInfo], member: MemberInfo) -> str:
    if member.hardlink_of is None or member.hardlink_of not in by_id:
        return ""
    return paths.display_path(by_id[member.hardlink_of].path)


def _root_info(root: Root) -> RootInfo:
    return RootInfo(
        root.id, root.path, root.enabled, root.read_only, root.prefer_rank, root.volume_id
    )


def _mtime(mtime_ns: int) -> datetime:
    """UTC time of a file; odd values (before 1970, far future) are clamped, never an error."""
    try:
        return _EPOCH + timedelta(microseconds=mtime_ns // 1000)
    except OverflowError:
        return datetime.max.replace(tzinfo=UTC) if mtime_ns > 0 else _EPOCH


def _member_info(
    kind: MatchKind,
    member: MatchMember,
    record: FileRecord,
    decision: Decision | None = None,
    meta: MediaMetadata | None = None,
) -> MemberInfo:
    evidence = member.evidence
    owner = evidence.get("hardlink_of")
    centre = evidence.get("centre") is True
    span = None if centre or kind is not MatchKind.VIDEO_CLIP else clip_range(evidence)
    by_sound = kind is MatchKind.SIMILAR_VIDEO and evidence.get("by") == "sound"
    base = MemberInfo(
        file_id=member.file_id,
        path=record.path,
        size=record.signature.size,
        mtime=_mtime(record.signature.mtime_ns),
        media_type=record.media_type.value,
        root_id=record.root_id,
        hardlink_of=owner if isinstance(owner, int) and not isinstance(owner, bool) else None,
        decision=None if decision is None else decision.choice.value,
        decided_by=None if decision is None else decision.source.value,
        reason="" if decision is None else decision.reason,
        centre=centre,
        by_sound=by_sound,
        clip_range=span,
        match_note=_match_note(kind, evidence, centre, by_sound, span),
        offset=json_number(evidence.get("offset")),
    )
    is_video = record.media_type is MediaType.VIDEO
    is_sound = record.media_type is MediaType.AUDIO
    if meta is None:
        # A clip group's long video and tag hints carry the length in the evidence.
        length = json_number(evidence.get("duration")) if is_video or is_sound else None
        return replace(base, duration=length)
    if is_sound:
        facts = _sound_facts(meta)
        return replace(
            base,
            duration=_seconds(meta.duration_ms) or json_number(evidence.get("duration")),
            bitrate=meta.bitrate,
            audio_codec=meta.codec,
            artist=meta.artist,
            album=meta.album,
            title=meta.title,
            track=meta.track,
            sample_rate=facts.sample_rate,
            channels=facts.channels,
            lossless=facts.lossless,
            has_cover=facts.has_cover,
        )
    if not is_video:
        return replace(base, width=meta.width, height=meta.height)
    return replace(
        base,
        width=meta.width,
        height=meta.height,
        duration=_seconds(meta.duration_ms) or json_number(evidence.get("duration")),
        fps=json_number(meta.extra.get("fps")),
        video_codec=meta.codec,
        bitrate=meta.bitrate,
    )


def _match_note(
    kind: MatchKind,
    evidence: Mapping[str, object],
    centre: bool,
    by_sound: bool,
    span: tuple[float, float] | None,
) -> str:
    """How a video or a sound file matched, in plain words; empty for other kinds of group."""
    if kind in (MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE, MatchKind.AUDIO_TAGS):
        return _sound_note(kind, evidence, centre)
    if kind is MatchKind.VIDEO_CLIP:
        if centre:
            return "the full video"
        return f"shows {range_text(*span)} of the full video" if span else "a part of the video"
    if kind is not MatchKind.SIMILAR_VIDEO:
        return ""
    if centre:
        return "the video the others were compared with"
    if by_sound:
        return "same sound over the whole length, but the picture differs"
    agree = json_number(evidence.get("agree"))
    samples = json_number(evidence.get("samples"))
    if agree is None or samples is None:
        return "same picture"
    return f"same picture in {round(agree * 100)}% of {int(samples)} moments compared"


def _sound_note(kind: MatchKind, evidence: Mapping[str, object], centre: bool) -> str:
    """How a sound file matched: what is alike, and what is not, for the user to decide by."""
    if kind is MatchKind.AUDIO_TAGS:
        note = "same artist and title in the tags, sound not compared"
        if evidence.get("different_length") is True:
            note += "; the lengths differ a lot, so probably not the same recording"
        return note
    what = "voice note" if kind is MatchKind.VOICE_NOTE else "recording"
    if centre:
        return f"the {what} the others were compared with"
    found = SoundEvidence.of(evidence)
    notes = [f"the same {what}" if found.sure else "nearly the same sound"]
    offset = json_number(evidence.get("offset")) or 0.0
    if abs(offset) >= _HEARD_OFFSET:
        notes.append(f"starts {abs(offset):.1f} s {'later' if offset > 0 else 'earlier'}")
    if not found.has_centre:
        notes.append(f"has {int(found.centre_coverage * 100)}% of the compared one")
    if not found.in_centre:
        notes.append(f"{100 - int(found.coverage * 100)}% of it is not in the compared one")
    return ", ".join(notes)


_HEARD_OFFSET = 0.1
"""Seconds. A lossy encoder adds a few hundredths of silence: nothing to tell people about."""


def _role(kind: str, member: MemberInfo) -> str:
    """A member's part in a video or sound group, for reports; empty for other kinds."""
    if kind == VIDEO_CLIP:
        return "full video" if member.centre else "clip"
    if kind == AUDIO_TAGS:
        return "tags only"
    if kind not in (SIMILAR_VIDEO, SIMILAR_AUDIO, VOICE_NOTE):
        return ""
    return "centre" if member.centre else "sound only" if member.by_sound else "copy"


def _group_info(
    group: MatchGroup,
    records: Mapping[int, FileRecord],
    decisions: Mapping[int, Decision] | None = None,
    metadata: Mapping[int, MediaMetadata] | None = None,
) -> GroupInfo:
    known = decisions or {}
    meta = metadata or {}
    members = tuple(
        _member_info(group.kind, m, records[m.file_id], known.get(m.file_id), meta.get(m.file_id))
        for m in group.members
        if m.file_id in records
    )
    # Stored members are ordered by distance, and one at distance 0 can come first: the
    # centre is found by its evidence, never by its place.
    sized = next((m for m in members if m.centre), members[0] if members else None)
    size = 0 if sized is None else sized.size
    return GroupInfo(group.id, group.kind.value, size, group.reclaimable_bytes, members)


def _seconds(milliseconds: int | None) -> float | None:
    return None if milliseconds is None or milliseconds <= 0 else milliseconds / 1000


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass(frozen=True, slots=True)
class _SoundFacts:
    """What the sound reader keeps in ``extra``, with values of another type left out."""

    sample_rate: int | None
    channels: int | None
    lossless: bool | None
    has_cover: bool | None


def _sound_facts(meta: MediaMetadata) -> _SoundFacts:
    def flag(name: str) -> bool | None:
        value = meta.extra.get(name)
        return value if isinstance(value, bool) else None

    return _SoundFacts(
        _whole(meta.extra.get("sample_rate")),
        _whole(meta.extra.get("channels")),
        flag("lossless"),
        flag("has_cover"),
    )


def _skipped(files: Iterable[TypeStat]) -> tuple[SkippedInfo, ...]:
    """Present videos and sound files when ffmpeg cannot be used: nothing can be read."""
    problem = ffmpeg_problem()
    if problem is None:
        return ()
    present = [s for s in files if s.status == FileStatus.PRESENT.value]
    counts = {
        media.value: sum(s.count for s in present if s.media_type == media.value)
        for media in (MediaType.VIDEO, MediaType.AUDIO)
    }
    return tuple(SkippedInfo(media, count, problem) for media, count in counts.items() if count)


def _readers_of(extensions: Iterable[str]) -> list[Reader]:
    """The readers of these kinds of file, so that no others are read along the way."""
    wanted = set(extensions)
    return [reader for reader in default_readers() if wanted & set(reader.extensions)]


def _scan_summary(result: ScanResult) -> ScanSummary:
    return ScanSummary(
        scan_id=result.scan_id,
        state=result.state.value,
        seen=result.seen,
        new=result.new,
        changed=result.changed,
        unchanged=result.unchanged,
        moved=result.moved,
        missing=result.missing,
        restored=result.restored,
        placeholders=result.placeholders,
        skipped_links=result.skipped_links,
        vanished=result.vanished,
        errors=result.errors,
        by_type=dict(result.by_type),
        unreachable_roots=tuple(result.unreachable_roots),
    )


def _exact_summary(result: ExactResult) -> ExactSummary:
    return ExactSummary(
        groups=result.groups,
        reclaimable_bytes=result.reclaimable_bytes,
        hardlink_sets=result.hardlink_sets,
        empty_files=result.empty_files,
        hashed_samples=result.partial.computed,
        hashed_full=result.full.computed,
        issue_count=result.issue_count,
        changed_files=len(result.changed),
        issues=tuple(IssueInfo(i.path, i.kind, i.message) for i in result.issues),
    )


def _scan_info(record: ScanRecord) -> ScanInfo:
    return ScanInfo(
        record.id, record.state.value, record.started_at, record.finished_at, dict(record.counters)
    )


def for_backend(name: str) -> str:
    """The backend registered for a setting value: "trash" is this system's bin."""
    return "quarantine" if name == "quarantine" else _system_bin()


def _system_bin() -> str:
    import sys

    return "recycle_bin" if sys.platform == "win32" else "trash"


def _kind(kind: str) -> MatchKind:
    if kind not in KINDS:
        raise ConfigError(f"a kind of group is one of {', '.join(KINDS)}, not {kind!r}")
    return MatchKind(kind)


def _media_type(name: str) -> MediaType:
    if name not in MEDIA_TYPES:
        raise ConfigError(f"a media type is one of {', '.join(MEDIA_TYPES)}, not {name!r}")
    return MediaType(name)


def _organize_plan_info(plan: OrganizePlan) -> OrganizePlanInfo:
    files = tuple(
        OrganizeFile(
            file_id=planned.file.id,
            path=planned.file.path,
            destination=planned.destination,
            in_place=planned.in_place,
            date=planned.date.local,
            date_source=planned.date.source.value,
            date_only=planned.date.date_only,
            date_conflict=_conflict_text(planned.date.conflict),
            # A tag the file lacks and the name does without (a track number) changes nothing.
            changes=tuple(c.describe() for c in planned.changes if c.before != c.after),
            note=planned.note,
        )
        for planned in plan.files
    )
    refused = tuple(OrganizeRefusal(r.path, r.code, r.message, r.file_id) for r in plan.refused)
    return OrganizePlanInfo(plan.target, plan.template, files, refused)


def _music_plan_info(plan: OrganizePlan) -> OrganizePlanInfo:
    return replace(_organize_plan_info(plan), leftovers=folders_with_leftovers(plan))


def _tag_report_info(report: TagReport) -> TagReportInfo:
    def files(records: Iterable[FileRecord]) -> tuple[TaggedFile, ...]:
        return tuple(TaggedFile(record.id, record.path) for record in records)

    return TagReportInfo(
        files=report.files,
        unread=files(report.unread),
        untagged=files(report.untagged),
        without_title=files(report.without_title),
        without_artist=files(report.without_artist),
        without_album=files(report.without_album),
        without_track=files(report.without_track),
        spellings=report.spellings,
        tracks=report.tracks,
        unavailable_reason=ffmpeg_problem(),
    )


def _untouched_roots(db: Database, root_ids: list[int] | None) -> list[OrganizeRefusal]:
    """The chosen folders nothing is proposed for, so that an empty result is not a riddle."""
    _usable, refused = chosen_roots(db, root_ids)
    found = []
    for refusal in refused:
        message = refusal.message
        if refusal.code == "root_read_only":
            message = f"{paths.display_path(refusal.path)} is read-only, so its tags stay"
        found.append(OrganizeRefusal(refusal.path, refusal.code, message))
    return found


def _tag_fix(proposal: TagProposal, only: str | None) -> TagFix | None:
    """A proposal as people pick it, with the changes for one reason ``only``; None if none."""
    reasons = {
        name: reason.value
        for name, reason in proposal.reasons.items()
        if only is None or reason.value == only
    }
    if not reasons:
        return None
    return TagFix(
        proposal.file.id,
        proposal.file.path,
        changes={name: proposal.changes[name] for name in reasons},
        before={name: proposal.before[name] for name in reasons},
        reasons=reasons,
    )


def _picked(fixes: list[TagFix], wanted: set[int]) -> list[TagFix]:
    """The fixes of these files. All must have one: a mistyped number must not pass silently."""
    unknown = wanted - {fix.file_id for fix in fixes}
    if unknown:
        numbers = ", ".join(str(file_id) for file_id in sorted(unknown))
        raise ConfigError(f"no tag fix is proposed for file {numbers}")
    return [fix for fix in fixes if fix.file_id in wanted]


def _tag_fix_info(report: RetagReport) -> TagFixInfo:
    results = tuple(
        ActionResult(
            r.file_id,
            r.path or Path(f"file {r.file_id}"),  # an id the library does not know
            r.state.value,
            r.code,
            r.message,
            r.where,
        )
        for r in report.results
    )
    return TagFixInfo(
        report.session_id,
        report.state.value,
        results,
        report.stopped,
        report.not_reached,
        report.problems,
    )


def _import_plan_info(plan: ImportPlan) -> ImportPlanInfo:
    files = tuple(
        ImportFile(
            planned.file.path,
            planned.destination,
            *_date_fields(planned.date),
            changes=tuple(change.describe() for change in planned.changes),
        )
        for planned in plan.files
    )
    known = tuple(ImportKnown(k.file.path, k.code, k.match, k.file_id) for k in plan.known)
    refused = tuple(OrganizeRefusal(r.path, r.code, r.message, r.file_id) for r in plan.refused)
    return ImportPlanInfo(plan.source, plan.target, plan.template, files, known, refused)


def _date_fields(date: DateInfo) -> tuple[datetime, str, bool, str | None]:
    return date.local, date.source.value, date.date_only, _conflict_text(date.conflict)


def _import_info(report: ImportReport) -> ImportInfo:
    results = tuple(
        ActionResult(
            r.file_id,
            r.source,
            r.state.value,
            r.code,
            r.message,
            r.destination if r.state is OpState.DONE else r.where,
        )
        for r in report.results
    )
    return ImportInfo(
        report.session_id,
        report.state.value,
        results,
        report.stopped,
        report.not_reached,
        report.problems,
    )


def _conflict_text(conflict: DateConflict | None) -> str | None:
    if conflict is None:
        return None
    when = conflict.name_date
    shown = when.date().isoformat() if conflict.date_only else when.isoformat(sep=" ")
    return f"the file name says {shown} ({conflict.pattern})"


def _organize_info(report: MoveReport) -> OrganizeInfo:
    results = tuple(
        ActionResult(
            r.file_id,
            r.source,
            r.state.value,
            r.code,
            r.message,
            r.destination if r.state is OpState.DONE else r.where,
        )
        for r in report.results
    )
    copied = len(report.copied)
    state = report.state.value
    return OrganizeInfo(report.session_id, state, results, copied, report.problems)


def _plan_info(plan: ActionPlan) -> PlanInfo:
    planned = {item.file.id: item.file.path for item in plan.items}
    files = tuple(
        PlanFile(
            item.file.id,
            item.group_id,
            item.file.path,
            item.destination,
            item.frees,
            tuple(keeper.record.path for keeper in item.keepers),
            goes_with=None if item.goes_with is None else planned.get(item.goes_with),
            reason=item.reason,
        )
        for item in plan.items
    )
    return PlanInfo(
        plan.kind.value,
        plan.backend,
        plan.groups,
        plan.bytes_freed,
        files,
        tuple(warning.message for warning in plan.warnings),
        plan.refused_groups,
    )


def _apply_info(report: ExecutionReport) -> ApplyInfo:
    results = tuple(
        ActionResult(r.file_id, r.path, r.state.value, r.code, r.message, r.stored)
        for r in report.results
    )
    return ApplyInfo(
        report.session_id, report.state.value, report.bytes_freed, results, report.problems
    )


def _undo_info(report: UndoReport) -> UndoInfo:
    results = tuple(
        ActionResult(r.file_id, r.original, r.state.value, r.code, r.message, r.restored)
        for r in report.results
    )
    renamed = tuple(r.restored for r in report.renamed if r.restored is not None)
    return UndoInfo(
        report.session_id,
        report.undone_session,
        report.state.value,
        results,
        renamed,
        report.problems,
    )


def _session_info(session: OpSession) -> SessionInfo:
    return SessionInfo(
        session.id,
        session.kind.value,
        session.state.value,
        session.created_at,
        session.finished_at,
        dict(session.summary),
    )


def _recovery_info(report: object) -> RecoveryInfo:
    settled = getattr(report, "settled", ())
    attention = getattr(report, "needs_attention", [])
    return RecoveryInfo(len(settled), tuple(s.reason for s in attention))


DONE, SKIPPED, FAILED, ATTENTION = (
    OpState.DONE.value,
    OpState.SKIPPED.value,
    OpState.FAILED.value,
    OpState.NEEDS_ATTENTION.value,
)
