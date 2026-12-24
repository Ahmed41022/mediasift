"""The paged model behind the group list.

A library can hold a hundred thousand groups, so the model never holds them all: it asks a
*page source* for the next page only when the view wants more (``canFetchMore``), with one
request in flight at a time. The source is a plain callable so the model can be tested
without a library; ``WorkerPageSource`` is the real one.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from mediasift.api import (
    AUDIO_TAGS,
    BURST,
    VIDEO_CLIP,
    GroupInfo,
    GroupPage,
    JobContext,
    Library,
    MemberInfo,
    PageCursor,
)
from mediasift.gui.common import (
    SOUND_KINDS,
    VIDEO_KINDS,
    centre_first,
    clock,
    describe_error,
    human_size,
    time_range,
)
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.icons import sound_icon
from mediasift.gui.images import ImageLoader, Key
from mediasift.gui.soundtext import song_name, sound_line
from mediasift.gui.worker import LibraryWorker

PAGE_SIZE = 200
SOUND_PAGE_SIZE = 50
"""A row of sounds takes a millisecond to measure (its height depends on its text), so a page of
them is kept to what the window can lay out without a pause that is felt."""
THUMBNAIL_SIDE = 96
TOOLTIP_PATHS = 12
ICON_CACHE = 512
ROW_MEMBERS = 4  # members described on a video or sound group's row before "and N more"
SHOWN_TYPES = frozenset({"image", "video", "audio"})  # a poster frame, a song's cover

GroupRole = Qt.ItemDataRole.UserRole + 1

# cursor of the last page (None for the first), how many to read, where to hand the page
PageSource = Callable[[PageCursor | None, int, Callable[[GroupPage], None]], None]

_Index = QModelIndex | QPersistentModelIndex


class WorkerPageSource:
    """Reads pages of one kind through the library worker, as quiet work.

    ``on_error`` hears about a failed read. The page is then answered as an empty last page,
    so the model stops waiting instead of asking again for ever.
    """

    def __init__(
        self, worker: LibraryWorker, kind: str, on_error: Callable[[str], None] | None = None
    ) -> None:
        self._worker = worker
        self._kind = kind
        self._on_error = on_error

    def __call__(
        self, cursor: PageCursor | None, limit: int, deliver: Callable[[GroupPage], None]
    ) -> None:
        kind = self._kind

        def work(library: Library, _job: JobContext) -> GroupPage:
            return library.list_groups(kind, limit=limit, after=cursor)

        def done(page: object) -> None:
            if isinstance(page, GroupPage):
                deliver(page)

        def failed(error: BaseException) -> None:
            if self._on_error is not None:
                self._on_error(describe_error(error))
            deliver(GroupPage((), None))

        self._worker.submit(tr("Reading groups"), work, on_done=done, on_error=failed, quiet=True)


def decision_text(group: GroupInfo) -> str:
    """Where the decisions of a group stand. A burst is about choosing a moment to keep."""
    kept = sum(1 for member in group.members if member.decision == "keep")
    removed = sum(1 for member in group.members if member.decision == "remove")
    if group.kind == BURST:
        if kept == 0:
            return tr("No moment chosen yet")
        return tr("{kept} chosen, {other} not chosen", kept=kept, other=len(group.members) - kept)
    if kept == 0 and removed == 0:
        return tr("Nothing decided yet")
    return tr("{kept} kept, {removed} to remove", kept=kept, removed=removed)


def group_text(group: GroupInfo) -> str:
    """Two short lines: what the group is, then what has been decided; a video group adds a
    third with each member's length, or for clips where each one is in the long video, and a
    sound group the song's name and a line for each file."""
    if group.kind == AUDIO_TAGS:  # a hint frees nothing
        files = tr("{count} {count:file|files}", count=len(group.members))
    else:
        files = tr(
            "{count} {count:file|files}, {size} to free",
            count=len(group.members),
            size=human_size(group.reclaimable_bytes),
        )
    text = f"{files}\n{decision_text(group)}"
    if group.kind in VIDEO_KINDS:
        text += "\n" + members_text(group)
    elif group.kind in SOUND_KINDS:
        text += "\n" + sounds_text(group)
    return text


def member_text(kind: str, member: MemberInfo) -> str:
    """One member of a video group in a few characters: its length, or its range in the long
    video for a clip, with "sound only" when only its sound matched."""
    if kind == VIDEO_CLIP and member.clip_range is not None:
        return tr("clip {range}", range=time_range(*member.clip_range))
    length = "—" if member.duration is None else clock(member.duration)
    if kind == VIDEO_CLIP and member.centre:
        return tr("full video {length}", length=length)
    if member.by_sound:
        return tr("{length} sound only", length=length)
    return length


def members_text(group: GroupInfo) -> str:
    """The members of a video group, the centre first, cut short after ``ROW_MEMBERS``."""
    members = centre_first(group.members)
    parts = [member_text(group.kind, member) for member in members[:ROW_MEMBERS]]
    hidden = len(members) - ROW_MEMBERS
    if hidden > 0:
        parts.append(tr("and {count} more", count=hidden))
    return " · ".join(parts)


def sounds_text(group: GroupInfo) -> str:
    """Artist and title when known, then length, format and bit rate of each file, the centre
    first, cut short after ``ROW_MEMBERS``."""
    members = centre_first(group.members)
    name = song_name(members)
    lines = [isolate_in_rtl(name)] if name else []
    lines += [sound_line(member) for member in members[:ROW_MEMBERS]]
    hidden = len(members) - ROW_MEMBERS
    if hidden > 0:
        lines.append(tr("and {count} more", count=hidden))
    return "\n".join(lines)


def group_tooltip(group: GroupInfo) -> str:
    """The paths of the members, one per line, cut short for very large groups."""
    lines = [isolate_in_rtl(member.path) for member in group.members[:TOOLTIP_PATHS]]
    hidden = len(group.members) - TOOLTIP_PATHS
    if hidden > 0:
        lines.append(tr("and {count} more", count=hidden))
    return "\n".join(lines)


def thumbnail_member_path(group: GroupInfo) -> tuple[str, str] | None:
    """Path and media type of the member to show: the one to keep, else the centre (found
    by its mark, not its place), else the first. Of sound files, one with a cover if any."""
    if not group.members:
        return None
    ordered = sorted(centre_first(group.members), key=lambda m: m.decision != "keep")
    chosen = next((m for m in ordered if m.has_cover), ordered[0])
    return str(chosen.path), chosen.media_type


class RowSizes(QStyledItemDelegate):
    """Draws rows as Qt does, and measures each one once for a width.

    The view asks for the size of every row whenever a page is added. Laying out the text of
    all of them again made each page slower than the one before.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._known: dict[int, tuple[GroupInfo, int, QSize]] = {}

    def forget(self) -> None:
        """For a list that starts again."""
        self._known.clear()

    def sizeHint(self, option: QStyleOptionViewItem, index: _Index) -> QSize:
        group = index.data(GroupRole)
        width = option.rect.width()
        known = self._known.get(group.id) if isinstance(group, GroupInfo) else None
        if known is not None and known[0] is group and known[1] == width:
            return known[2]
        size = super().sizeHint(option, index)
        if isinstance(group, GroupInfo):
            self._known[group.id] = (group, width, size)
        return size


class GroupsModel(QAbstractListModel):
    """Groups in API order (most space freed first), loaded one page at a time."""

    page_loaded = Signal(int)  # how many rows the page added
    state_changed = Signal()  # loading or "more to load" changed

    def __init__(
        self,
        source: PageSource,
        loader: ImageLoader | None = None,
        page_size: int = PAGE_SIZE,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        self._source = source
        self._loader = loader
        self._page_size = page_size
        self._groups: list[GroupInfo] = []
        self._rows: dict[int, int] = {}
        self._next: PageCursor | None = None
        self._more = False
        self._loading = False
        self._generation = 0
        self._waiting: dict[Key, set[int]] = {}
        self._icons: OrderedDict[Key, QIcon] = OrderedDict()
        self._neutral: QIcon | None = None
        self._sound: QIcon | None = None
        if loader is not None:
            loader.loaded.connect(self._thumbnail_loaded)
            loader.failed.connect(self._thumbnail_failed)

    # --- paging ---

    @property
    def loading(self) -> bool:
        return self._loading

    @property
    def has_more(self) -> bool:
        """True when the library holds more groups than are loaded (or are on their way)."""
        return self._more

    def reload(self) -> None:
        """Start again from the first page, for example after a job changed the groups.

        A page still on its way from before is ignored when it arrives.
        """
        self.beginResetModel()
        self._generation += 1
        self._groups = []
        self._rows = {}
        self._next = None
        self._waiting = {}
        self._more = True
        self._loading = False
        self.endResetModel()
        self._request()

    def canFetchMore(self, parent: _Index = QModelIndex()) -> bool:  # noqa: B008
        return not parent.isValid() and self._more and not self._loading

    def fetchMore(self, parent: _Index = QModelIndex()) -> None:  # noqa: B008
        if self.canFetchMore(parent):
            self._request()

    def _request(self) -> None:
        generation = self._generation
        self._loading = True
        self.state_changed.emit()

        def deliver(page: GroupPage) -> None:
            if generation == self._generation:
                self._append(page)

        self._source(self._next, self._page_size, deliver)

    def _append(self, page: GroupPage) -> None:
        fresh = [group for group in page.groups if group.id not in self._rows]
        if fresh:
            first = len(self._groups)
            self.beginInsertRows(QModelIndex(), first, first + len(fresh) - 1)
            for offset, group in enumerate(fresh):
                self._rows[group.id] = first + offset
            self._groups.extend(fresh)
            self.endInsertRows()
        self._next = page.next
        self._more = page.next is not None
        self._loading = False
        self.state_changed.emit()
        self.page_loaded.emit(len(fresh))

    # --- the model ---

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._groups)

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._groups):
            return None
        group = self._groups[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return group_text(group)
        if role == GroupRole:
            return group
        if role == Qt.ItemDataRole.ToolTipRole:
            return group_tooltip(group)
        if role == Qt.ItemDataRole.DecorationRole:
            return self._thumbnail(group)
        return None

    def group_at(self, row: int) -> GroupInfo | None:
        return self._groups[row] if 0 <= row < len(self._groups) else None

    def row_of(self, group_id: int) -> int | None:
        """The row of a loaded group, None when it is not loaded."""
        return self._rows.get(group_id)

    def replace_group(self, group: GroupInfo) -> bool:
        """Show a changed group in its row. False when that group is not loaded."""
        row = self._rows.get(group.id)
        if row is None:
            return False
        self._groups[row] = group
        index = self.index(row)
        self.dataChanged.emit(index, index)
        return True

    # --- thumbnails ---

    def _neutral_icon(self) -> QIcon:
        if self._neutral is None:
            style = QApplication.style()
            self._neutral = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        return self._neutral

    def _plain_icon(self, media_type: str) -> QIcon:
        """What is shown for a file whose picture is missing or not there yet."""
        if media_type != "audio":
            return self._neutral_icon()
        if self._sound is None:
            self._sound = sound_icon(THUMBNAIL_SIDE)
        return self._sound

    def _thumbnail(self, group: GroupInfo) -> QIcon:
        """The picture of one member, requested the first time a row asks for it.

        A video shows its poster frame and a song its cover. A picture still loading, one that
        failed and a sound file without a cover show a plain icon: that is no error worth a
        message here.
        """
        chosen = thumbnail_member_path(group)
        if self._loader is None or chosen is None or chosen[1] not in SHOWN_TYPES:
            return self._neutral_icon()
        plain = self._plain_icon(chosen[1])
        if chosen[1] == "audio" and all(m.has_cover is False for m in group.members):
            return plain  # known already: nothing to read
        key = self._loader.key(chosen[0], THUMBNAIL_SIDE)
        icon = self._icons.get(key)
        if icon is not None:
            self._icons.move_to_end(key)
            return icon
        image = self._loader.cached(chosen[0], THUMBNAIL_SIDE)
        if image is not None:
            icon = QIcon(QPixmap.fromImage(image))
            self._remember(key, icon)
            return icon
        if self._loader.error(chosen[0], THUMBNAIL_SIDE) is None:
            self._waiting.setdefault(key, set()).add(group.id)
            self._loader.request(chosen[0], THUMBNAIL_SIDE)
        return plain

    def _remember(self, key: Key, icon: QIcon) -> None:
        self._icons[key] = icon
        while len(self._icons) > ICON_CACHE:
            self._icons.popitem(last=False)

    def _thumbnail_loaded(self, key: object, _image: object) -> None:
        if not isinstance(key, tuple):
            return
        for group_id in self._waiting.pop(key, ()):
            row = self._rows.get(group_id)
            if row is not None:
                index = self.index(row)
                self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])

    def _thumbnail_failed(self, key: object, _message: str) -> None:
        if isinstance(key, tuple):
            self._waiting.pop(key, None)
