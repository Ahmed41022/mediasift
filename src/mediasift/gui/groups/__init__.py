"""The list of groups of one kind, on the left of each review page.

``GroupsPage(worker, kind)`` keeps the contract from 4.1: ``refresh()`` and the
``group_selected`` signal carrying an ``api.GroupInfo`` or None. The keyboard review (4.4)
uses ``current_group``, ``select_next``, ``select_previous``, ``select_group`` and
``replace_group``. After files were moved, ``refresh(go_on=True)`` selects the next group with
something to decide.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QItemSelectionModel,
    QModelIndex,
    QSize,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    AUDIO_TAGS,
    BURST,
    SIMILAR,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    VOICE_NOTE,
    GroupCount,
    GroupInfo,
    JobContext,
    Library,
    ffmpeg_problem,
)
from mediasift.gui.common import (
    FFMPEG_KINDS,
    SOUND_KINDS,
    describe_error,
    find_button_text,
    human_size,
    no_ffmpeg_text,
    one_search_text,
)
from mediasift.gui.flow import WrapLabel
from mediasift.gui.groups.model import (
    PAGE_SIZE,
    SOUND_PAGE_SIZE,
    THUMBNAIL_SIDE,
    GroupRole,
    GroupsModel,
    PageSource,
    RowSizes,
    WorkerPageSource,
)
from mediasift.gui.i18n import tr
from mediasift.gui.images import ImageLoader
from mediasift.gui.worker import LibraryWorker

__all__ = ["GroupRole", "GroupsModel", "GroupsPage", "PageSource", "WorkerPageSource"]


def _not_searched(kind: str) -> str:
    """Which button finds this kind of group."""
    text = tr(
        'Not searched yet. Press "{button}" on the Overview page.', button=find_button_text(kind)
    )
    return f"{text}\n{one_search_text()}" if kind in SOUND_KINDS else text


def _nothing_found(kind: str) -> str:
    texts = {
        BURST: tr("No bursts were found."),
        SIMILAR: tr("No similar pictures were found."),
        SIMILAR_VIDEO: tr("No similar videos were found."),
        VIDEO_CLIP: tr("No clips of longer videos were found."),
        SIMILAR_AUDIO: tr("No copies of one recording were found."),
        VOICE_NOTE: tr("No copies of voice notes were found."),
        AUDIO_TAGS: tr("No other files with the same artist and title were found."),
    }
    return texts.get(kind, tr("No exact duplicates were found."))


def _nothing_left(kind: str) -> str:
    """For a page whose groups are all done, or lost their files another way."""
    return tr(
        "Nothing left here: the files of the groups that were found were moved or changed, or "
        'are gone. After adding new files or changing others, scan and press "{button}" again: '
        "there may be more.",
        button=find_button_text(kind),
    )


GO_ON_PAGES = 20
"""Pages read to find a group with something to decide, before the first group will do."""


def is_open(group: GroupInfo) -> bool:
    """Whether something in the group is still to be decided."""
    return any(member.decision not in ("keep", "remove") for member in group.members)


Counted = tuple[GroupCount, str | None]  # the count, and why ffmpeg cannot be used


class GroupsPage(QWidget):
    """Groups of ``kind``, the ones that free most first, loaded a page at a time."""

    group_selected = Signal(object)  # GroupInfo or None

    def __init__(
        self,
        worker: LibraryWorker,
        kind: str,
        parent: QWidget | None = None,
        *,
        source: PageSource | None = None,
        loader: ImageLoader | None = None,
        page_size: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(f"groups_{kind}")
        self._worker = worker
        self.kind = kind
        self.loader = loader or ImageLoader(parent=self)
        self._source = source or WorkerPageSource(worker, kind, self._read_failed)
        if page_size is None:
            page_size = SOUND_PAGE_SIZE if kind in SOUND_KINDS else PAGE_SIZE
        self.model = GroupsModel(self._source, self.loader, page_size, parent=self)
        # The view asks for every row again when a page is added. This passes the model on
        # unchanged, but answers that itself, where the model would run Python for each row:
        # with 50,000 rows a page took a third of a second.
        self._rows = QSortFilterProxyModel(self)
        self._rows.setSourceModel(self.model)
        self._sizes = RowSizes(self)
        self._count: GroupCount | None = None
        self.ffmpeg_problem: str | None = None  # on a page of videos or sounds
        self._first_page_in = False
        self._restore: int | None = None
        self._advance_to: int | None = None
        self._go_on: list[int] | None = None  # after an apply: the groups to look at first
        self._pages_read = 0
        self._announced: int | None = None

        self.header = WrapLabel()
        self.header.setObjectName("groupsHeader")
        self.empty = WrapLabel()
        self.empty.setObjectName("groupsEmpty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.list = QListView()
        self.list.setObjectName("groupList")
        self.list.setModel(self._rows)
        # A row of sounds has a line for each file, so rows differ in height there.
        self.list.setUniformItemSizes(kind not in SOUND_KINDS)
        if kind in SOUND_KINDS:
            self.list.setItemDelegate(self._sizes)
        self.list.setWordWrap(True)
        self.list.setIconSize(QSize(THUMBNAIL_SIDE, THUMBNAIL_SIDE))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.list.selectionModel().currentChanged.connect(self._current_changed)
        self.model.page_loaded.connect(self._page_loaded)

        self._stack = QStackedLayout()
        self._stack.addWidget(self.list)
        self._stack.addWidget(self.empty)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.header)
        layout.addLayout(self._stack)
        self._show_header()

    # --- loading ---

    def refresh(self, *, go_on: bool = False) -> None:
        """Count the groups and start again from the first page.

        The group that is selected stays selected when it is still there. With ``go_on`` the
        next one that has something to decide is selected instead, also when another refresh
        comes before it is found.
        """
        current = self.current_group()
        if go_on:
            self._go_on = self._ids_from(self.list.currentIndex().row())
        self._pages_read = 0
        self._restore = None if current is None else current.id
        self._advance_to = None
        self._count = None
        self._first_page_in = False
        self._announced = None
        kind = self.kind

        def work(library: Library, _job: JobContext) -> Counted:
            # Asked once the library is open, as its config.toml may name the programs.
            problem = ffmpeg_problem() if kind in FFMPEG_KINDS else None
            return library.count_groups(kind), problem

        self._worker.submit(
            tr("Counting groups"),
            work,
            on_done=self._counted,
            on_error=self._read_failed_error,
            quiet=True,
        )
        self._sizes.forget()
        self.model.reload()

    def _counted(self, counted: object) -> None:
        if isinstance(counted, tuple) and isinstance(counted[0], GroupCount):
            self._count, self.ffmpeg_problem = counted
            self._show_header()
            self._show_state()

    def _read_failed(self, message: str) -> None:
        self.header.setText(tr("The groups could not be read: {error}", error=message))

    def _read_failed_error(self, error: BaseException) -> None:
        self._read_failed(describe_error(error))

    def _ids_from(self, row: int) -> list[int]:
        """The loaded groups from a row on."""
        groups = map(self.model.group_at, range(max(0, row), self.model.rowCount()))
        return [group.id for group in groups if group is not None]

    def _page_loaded(self, _added: int) -> None:
        self._pages_read += 1
        if self._go_on is not None:
            self._first_page_in = True
            self._select_open(self._go_on)
        elif not self._first_page_in:
            self._first_page_in = True
            self._select_after_reload()
        elif self._advance_to is not None:
            row, self._advance_to = self._advance_to, None
            self._select_row(row)
        self._show_state()

    def _select_open(self, wanted: list[int]) -> None:
        """Select the first of ``wanted`` with something to decide, else the first such group
        of all, else the first group. A page more is read when none is loaded yet."""
        if self.list.currentIndex().isValid():
            self._go_on = None  # the person has chosen one meanwhile
            return
        rows = [row for i in wanted if (row := self.model.row_of(i)) is not None]
        for row in (*rows, *range(self.model.rowCount())):
            group = self.model.group_at(row)
            if group is not None and is_open(group):
                break
        else:
            if self.model.has_more and self._pages_read < GO_ON_PAGES:
                self.model.fetchMore()
                return
            row = 0
        self._go_on = self._restore = None
        if self.model.rowCount():
            self._select_row(row, force=True)
        else:
            self._announce(None)

    def _select_after_reload(self) -> None:
        row = None if self._restore is None else self.model.row_of(self._restore)
        self._restore = None
        if row is None and self.model.rowCount():
            row = 0
        if row is None:
            self._announce(None)
        else:
            self._select_row(row, force=True)

    # --- what is shown ---

    def _show_header(self) -> None:
        if self._count is None:
            self.header.setText(tr("Reading groups"))
            return
        if self.kind == AUDIO_TAGS:
            text = tr(
                "{groups} {groups:group, only a hint|groups, only hints}", groups=self._count.groups
            )
        else:
            text = tr(
                "{count} {count:group|groups}, {size} to free",
                count=self._count.groups,
                size=human_size(self._count.reclaimable_bytes),
            )
        if self.ffmpeg_problem is not None and self._count.groups:
            text += "\n" + no_ffmpeg_text(
                self.ffmpeg_problem, self.kind
            )  # the list is there, unplayable
        self.header.setText(text)

    def _show_state(self) -> None:
        """The empty-state message when there is nothing to list, else the list.

        Without ffmpeg a page of videos or sounds says so and what to do, rather than "nothing
        found".
        """
        if self.model.rowCount() or not self._first_page_in or self._count is None:
            self._stack.setCurrentWidget(self.list)
            return
        searched = self._count.searched_at is not None
        if self._count.gone:
            self.empty.setText(_nothing_left(self.kind))
        elif self.ffmpeg_problem is not None:
            self.empty.setText(no_ffmpeg_text(self.ffmpeg_problem, self.kind))
        elif searched:
            self.empty.setText(_nothing_found(self.kind))
        else:
            self.empty.setText(_not_searched(self.kind))
        self._stack.setCurrentWidget(self.empty)

    # --- selection ---

    def current_group(self) -> GroupInfo | None:
        group = self.list.currentIndex().data(GroupRole)
        return group if isinstance(group, GroupInfo) else None

    def select_group(self, group_id: int) -> bool:
        """Select a loaded group by id. False when it is not in the loaded rows."""
        row = self.model.row_of(group_id)
        if row is None:
            return False
        self._select_row(row)
        return True

    def select_next(self) -> bool:
        """Move down one group, loading the next page when the end of the loaded rows is
        reached. False when there is nothing below (or the next page is still coming)."""
        row = self.list.currentIndex().row() + 1
        if row < self.model.rowCount():
            self._select_row(row)
            return True
        if self.model.has_more:
            self._advance_to = row
            self.model.fetchMore()
            return True
        return False

    def select_previous(self) -> bool:
        row = self.list.currentIndex().row() - 1
        if row < 0:
            return False
        self._select_row(row)
        return True

    def replace_group(self, group: GroupInfo) -> None:
        """Show a changed group (after a decision) and tell listeners if it is selected."""
        if not self.model.replace_group(group):
            return
        current = self.current_group()
        if current is not None and current.id == group.id:
            self._announce(group)

    def _select_row(self, row: int, *, force: bool = False) -> None:
        index = self._rows.mapFromSource(self.model.index(row))
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect
        self.list.selectionModel().setCurrentIndex(index, flags)
        self.list.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        group = self.model.group_at(row)
        if force and group is not None and self._announced != group.id:
            self._announce(group)

    def _current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        group = current.data(GroupRole)
        self._announce(group if isinstance(group, GroupInfo) else None)

    def _announce(self, group: GroupInfo | None) -> None:
        self._announced = None if group is None else group.id
        self.group_selected.emit(group)
