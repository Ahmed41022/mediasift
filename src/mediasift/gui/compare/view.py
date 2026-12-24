"""The files of one group side by side, zoomed and panned together, with their differences.

Pictures are previews of at most ``PREVIEW_SIDE`` pixels on their long side. 2048 keeps a
picture sharp at fit size on a 4K screen and when zoomed a few steps on a common screen,
while one preview stays near 12 MB in memory and decodes in a fraction of a second; the
compare view keeps its own small cache of them (``PREVIEW_CACHE``) so large previews never
push the small thumbnails of other views out of theirs. "100%" still means one pixel of the
*file* per screen pixel: the preview is scaled up by the ratio of the file's size (from
``Library.file_details``) to the preview's, which is exact for files up to 2048 pixels.

Answers arrive late and out of order, so each one is checked against what is shown now: the
details carry the generation of the group they were read for, and pictures are matched by
the key the current panes asked for.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    EXACT,
    FileDetails,
    GroupInfo,
    JobContext,
    Library,
    MediaSiftError,
    MemberInfo,
)
from mediasift.gui.common import describe_error, human_size
from mediasift.gui.compare.details import (
    AUDIO_FIELDS,
    FIELDS,
    DetailsTable,
    Facts,
    compare_rows,
    facts_of_details,
    facts_of_member,
)
from mediasift.gui.compare.pane import SHOWN_TYPES, MemberPane
from mediasift.gui.compare.viewstate import FIT, STEP, ViewState
from mediasift.gui.i18n import tr
from mediasift.gui.images import ImageLoader, Key
from mediasift.gui.worker import LibraryWorker

PREVIEW_SIDE = 2048
PREVIEW_CACHE = 12


Details = tuple[FileDetails | None, ...]


def read_details(file_ids: Sequence[int]) -> Callable[[Library, JobContext], Details]:
    """Work for the worker: the details of each file, None for one the library lost."""

    def work(library: Library, _job: JobContext) -> Details:
        found: list[FileDetails | None] = []
        for file_id in file_ids:
            try:
                found.append(library.file_details(file_id))
            except MediaSiftError:
                found.append(None)
        return tuple(found)

    return work


def group_heading(group: GroupInfo) -> str:
    """How many files, and their size: one size for identical copies, the total otherwise."""
    if group.kind == EXACT:
        return tr(
            "{count} {count:file|files}, {size} each",
            count=len(group.members),
            size=human_size(group.size),
        )
    return tr(
        "{count} {count:file|files}, {size} in all",
        count=len(group.members),
        size=human_size(sum(m.size for m in group.members)),
    )


class RowArea(QScrollArea):
    """The row of panes, which scrolls sideways only. It is as high as the panes need, so a low
    window scrolls the page rather than cutting their pictures off."""

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        row = self.widget()
        if row is None:
            return hint
        needed = row.minimumSizeHint().height() + self.horizontalScrollBar().sizeHint().height()
        return QSize(hint.width(), max(hint.height(), needed))


class CompareView(QWidget):
    """The members of the selected group, one pane each, and a table of their differences.

    Kept from 4.1: ``CompareView(worker)``, ``show_group(group)`` and ``group``. For the
    keyboard review: ``members()``, ``current_index``, ``set_current``, ``member_activated``,
    ``update_decisions`` and the zoom commands.
    """

    member_activated = Signal(int)  # file id of the pane clicked
    fields = FIELDS  # the rows of the details table

    def __init__(
        self,
        worker: LibraryWorker,
        parent: QWidget | None = None,
        *,
        loader: ImageLoader | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("compareView")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._worker = worker
        self.loader = loader if loader is not None else ImageLoader(PREVIEW_CACHE, self)
        self.loader.loaded.connect(self._picture_loaded)
        self.loader.failed.connect(self._picture_failed)
        self.group: GroupInfo | None = None
        self.panes: list[MemberPane] = []
        self.details: Details = ()
        self._generation = 0
        self._current = -1
        self._view: ViewState = FIT
        self._waiting: dict[Key, list[int]] = {}  # picture asked for -> panes showing it
        self._syncing = False

        self.text = QLabel(tr("Choose a group to compare its files."))
        self.text.setObjectName("compareText")
        self.text.setWordWrap(True)
        self.buttons = self._make_buttons()
        top = QHBoxLayout()
        top.addWidget(self.text, 1)
        for button in self.buttons.values():
            top.addWidget(button)

        self.row = QWidget()
        self.row.setObjectName("compareRow")
        self.row_layout = QHBoxLayout(self.row)
        self.row_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = RowArea()
        self.scroll_area.setObjectName("compareScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setWidget(self.row)
        self.table = DetailsTable()
        media = QWidget()
        self.media_layout = QVBoxLayout(media)  # the panes, and a video view's player
        self.media_layout.setContentsMargins(0, 0, 0, 0)
        self.media_layout.addWidget(self.scroll_area, 1)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(media)
        splitter.addWidget(self.table)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([3 * self.height(), self.height()])  # pictures first
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(splitter, 1)
        self._set_enabled(False)

    def _make_buttons(self) -> dict[str, QPushButton]:
        made = {}
        for name, text, tip, slot in (
            ("compareZoomOut", tr("−"), tr("Zoom out (-)"), self.zoom_out),
            ("compareZoomIn", tr("+"), tr("Zoom in (+)"), self.zoom_in),
            ("compareFit", tr("Fit"), tr("Show the whole pictures"), self.fit),
            ("compareActual", tr("100%"), tr("One pixel of the file per screen pixel"), None),
        ):
            button = QPushButton(text)
            button.setObjectName(name)
            button.setToolTip(tip)
            button.clicked.connect(slot or self.actual_size)
            made[name] = button
        return made

    # --- the group ---

    def show_group(self, group: GroupInfo | None) -> None:
        """Show ``group`` (nothing for None). Anything still on its way for another is dropped."""
        self._generation += 1
        self.group = group
        self._waiting.clear()
        self.details = ()
        self._view = FIT
        self._clear_panes()
        if group is None or not group.members:
            self.text.setText(tr("Choose a group to compare its files."))
            self.table.show_rows([], [])
            self._set_enabled(False)
            return
        self.text.setText(group_heading(group))
        for index, member in enumerate(group.members):
            self._add_pane(index, member)
        self.scroll_area.updateGeometry()
        self._set_enabled(True)
        self.set_current(0)
        self._show_table()
        self._request_details(group)

    def members(self) -> tuple[MemberInfo, ...]:
        return () if self.group is None else self.group.members

    def update_decisions(self, group: GroupInfo) -> None:
        """New badges and reasons for the group shown, keeping its pictures and view.

        A group with other members than the one shown is shown afresh instead; another
        group altogether is ignored, as it is not on screen.
        """
        if self.group is None or group.id != self.group.id:
            return
        shown = [m.file_id for m in self.group.members]
        if sorted(shown) != sorted(m.file_id for m in group.members):
            self.show_group(group)
            return
        by_id = {m.file_id: m for m in group.members}
        # Keep the order on screen: 4.4 moves through the panes by index.
        self.group = replace(group, members=tuple(by_id[file_id] for file_id in shown))
        for pane in self.panes:
            pane.set_decision(by_id[pane.member.file_id])

    def _add_pane(self, index: int, member: MemberInfo) -> None:
        pane = MemberPane(member)
        pane.pressed.connect(partial(self.set_current, index))
        pane.clicked.connect(partial(self._activated, index))
        pane.picture.view_changed.connect(partial(self._pane_view_changed, index))
        self.panes.append(pane)
        self.row_layout.addWidget(pane, 1)
        self._first_picture(index, member)

    def _first_picture(self, index: int, member: MemberInfo) -> None:
        """Ask for what the new pane shows: the picture, a video's poster or a song's cover."""
        if member.media_type in SHOWN_TYPES or member.has_cover:
            self._request_picture(index, member)

    def _clear_panes(self) -> None:
        for pane in self.panes:
            self.row_layout.removeWidget(pane)
            pane.hide()
            pane.deleteLater()
        self.panes = []
        self._current = -1

    def _set_enabled(self, enabled: bool) -> None:
        for button in self.buttons.values():
            button.setEnabled(enabled)

    # --- the current pane ---

    @property
    def current_index(self) -> int:
        """The pane with the focus frame, -1 when nothing is shown."""
        return self._current

    def set_current(self, index: int) -> None:
        """Frame pane ``index`` and scroll it into view."""
        if not 0 <= index < len(self.panes):
            return
        if 0 <= self._current < len(self.panes):
            self.panes[self._current].set_current(False)
        self._current = index
        pane = self.panes[index]
        pane.set_current(True)
        self._scroll_to(pane)

    def _scroll_to(self, pane: MemberPane) -> None:
        """Bring ``pane`` into view. Qt's own way forgets that in a right-to-left window the
        scroll bar counts from the right, and leaves the last files out of sight."""
        if self.layoutDirection() != Qt.LayoutDirection.RightToLeft:
            self.scroll_area.ensureWidgetVisible(pane, 0, 0)
            return
        left = pane.mapTo(self.scroll_area.viewport(), QPoint(0, 0)).x()
        over = left + pane.width() - self.scroll_area.viewport().width()
        bar = self.scroll_area.horizontalScrollBar()
        if left < 0:
            bar.setValue(bar.value() - left)
        elif over > 0:
            bar.setValue(bar.value() - over)

    def _activated(self, index: int) -> None:
        if 0 <= index < len(self.panes):
            self.member_activated.emit(self.panes[index].member.file_id)

    # --- zoom and pan, the same relative view in every pane ---

    @property
    def view_state(self) -> ViewState:
        return self._view

    def zoom_in(self) -> None:
        self._zoom_by(STEP)

    def zoom_out(self) -> None:
        self._zoom_by(1 / STEP)

    def fit(self) -> None:
        self._apply(FIT)

    def actual_size(self) -> None:
        """One pixel of the current pane's file per screen pixel; the others follow."""
        pane = self.panes[self._current] if 0 <= self._current < len(self.panes) else None
        zoom = None if pane is None else pane.picture.actual_size_zoom()
        if zoom is None:
            zoom = next(
                (z for p in self.panes if (z := p.picture.actual_size_zoom()) is not None), None
            )
        if zoom is not None:
            self._apply(ViewState(zoom, self._view.cx, self._view.cy))

    def _zoom_by(self, factor: float) -> None:
        """Zoom about the centre, through a pane with a picture so the view is clamped."""
        order = [self._current, *range(len(self.panes))] if self._current >= 0 else []
        for index in order:
            picture = self.panes[index].picture
            if picture.has_picture:
                picture.zoom_by(factor)  # announced, so the others follow
                return
        self._apply(ViewState(self._view.zoom * factor, self._view.cx, self._view.cy))

    def _apply(self, state: ViewState) -> None:
        self._syncing = True
        try:
            for pane in self.panes:
                pane.picture.set_view(state)
            self._view = self._first_picture_state(state)
        finally:
            self._syncing = False

    def _first_picture_state(self, fallback: ViewState) -> ViewState:
        """The view as a pane with a picture clamps it, so later steps start from there."""
        for pane in self.panes:
            if pane.picture.has_picture:
                return pane.picture.state
        return fallback

    def _pane_view_changed(self, index: int, state: object) -> None:
        """A person zoomed or panned pane ``index``: move the others to the same view."""
        if self._syncing or not isinstance(state, ViewState):
            return
        self._syncing = True
        try:
            self._view = state
            for other, pane in enumerate(self.panes):
                if other != index:
                    pane.picture.set_view(state)
        finally:
            self._syncing = False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.zoom_out()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # --- pictures ---

    def _request_picture(self, index: int, member: MemberInfo) -> None:
        cached = self.loader.cached(member.path, PREVIEW_SIDE)
        error = self.loader.error(member.path, PREVIEW_SIDE)
        if cached is not None:
            self._show_picture(index, cached)
        elif error is not None:
            self._show_failure(index, error)
        else:
            key = self.loader.key(member.path, PREVIEW_SIDE)
            self._waiting.setdefault(key, []).append(index)
            self.loader.request(member.path, PREVIEW_SIDE)

    def _picture_loaded(self, key: object, image: object) -> None:
        if not isinstance(image, QImage):
            return
        for index in self._waiting.pop(key, []) if isinstance(key, tuple) else []:
            self._show_picture(index, image)

    def _picture_failed(self, key: object, message: str) -> None:
        for index in self._waiting.pop(key, []) if isinstance(key, tuple) else []:
            self._show_failure(index, message)

    def _show_picture(self, index: int, image: QImage) -> None:
        pane = self.panes[index]
        pane.show_image(image)
        self._sync_new_picture(pane)

    def _show_failure(self, index: int, message: str) -> None:
        if self.panes[index].member.media_type == "audio":
            return  # a cover that cannot be read: the pane says already what it can show
        self.panes[index].show_message(tr("This picture cannot be shown: {reason}", reason=message))

    def _sync_new_picture(self, pane: MemberPane) -> None:
        """A picture that arrives late joins the view the others already have."""
        self._syncing = True
        try:
            pane.picture.set_view(self._view)
        finally:
            self._syncing = False

    # --- details ---

    def _request_details(self, group: GroupInfo) -> None:
        generation = self._generation
        self._worker.submit(
            tr("Read the details of the files"),
            read_details([m.file_id for m in group.members]),
            on_done=partial(self._details_read, generation),
            on_error=partial(self._details_failed, generation),
            quiet=True,
        )

    def _details_read(self, generation: int, result: object) -> None:
        if generation != self._generation or not isinstance(result, tuple):
            return  # read for a group that is no longer shown
        if len(result) != len(self.panes):
            return
        self.details = tuple(d if isinstance(d, FileDetails) else None for d in result)
        for pane, found in zip(self.panes, self.details, strict=True):
            if found is not None:
                pane.picture.set_original_size(found.width, found.height)
        self._show_table()

    def _details_failed(self, generation: int, error: BaseException) -> None:
        if generation != self._generation:
            return
        self.text.setText(tr("The details cannot be read: {reason}", reason=describe_error(error)))

    def _show_table(self) -> None:
        facts: list[Facts] = []
        for index, member in enumerate(self.members()):
            found = self.details[index] if index < len(self.details) else None
            facts.append(facts_of_member(member) if found is None else facts_of_details(found))
        titles = [member.path.name for member in self.members()]
        sounds = bool(facts) and all(f.media_type == "audio" for f in facts)
        fields = AUDIO_FIELDS if sounds else self.fields  # exact copies of songs too
        self.table.show_rows(titles, compare_rows(facts, fields))
