"""The first page: what is in the library, and the jobs that fill it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    AUDIO_TAGS,
    BURST,
    EXACT,
    KINDS,
    SIMILAR,
    SIMILAR_AUDIO,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    GroupCount,
    JobContext,
    Library,
    LibraryStats,
)
from mediasift.gui.common import (
    find_button_text,
    find_label,
    find_work,
    human_size,
    kind_title,
    one_search_text,
    when,
)
from mediasift.gui.flow import FlowLayout, WrapLabel
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.worker import LibraryWorker

FolderChooser = Callable[[QWidget], str | None]


def ask_for_folder(parent: QWidget) -> str | None:
    """The system's folder dialog. Tests replace it."""
    chosen = QFileDialog.getExistingDirectory(parent, tr("Add a folder"))
    return chosen or None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """What the overview shows, read in one go on the worker thread."""

    stats: LibraryStats
    counts: tuple[GroupCount, ...]


def read_snapshot(library: Library, _job: JobContext) -> Snapshot:
    return Snapshot(library.stats(), tuple(library.count_groups(kind) for kind in KINDS))


class OverviewPage(QWidget):
    """Counts, folders and the buttons that start the jobs."""

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewPage")
        self._worker = worker
        self.choose_folder: FolderChooser = ask_for_folder
        self.snapshot: Snapshot | None = None

        self.library_label = WrapLabel()
        self.library_label.setObjectName("libraryFolder")
        self.files_label = QLabel(tr("Loading…"))
        self.files_label.setObjectName("filesSummary")
        self.scan_label = QLabel("")
        self.scan_label.setObjectName("lastScan")
        self.roots_label = WrapLabel()
        self.roots_label.setObjectName("rootsList")
        self.kind_labels: dict[str, QLabel] = {}

        library_box = QGroupBox(tr("Library"))
        library_layout = QVBoxLayout(library_box)
        for label in (self.library_label, self.files_label, self.scan_label, self.roots_label):
            library_layout.addWidget(label)

        groups_box = QGroupBox(tr("Groups found"))
        grid = QGridLayout(groups_box)
        for row, kind in enumerate(KINDS):
            value = WrapLabel("—")
            value.setObjectName(f"count_{kind}")
            self.kind_labels[kind] = value
            grid.addWidget(QLabel(kind_title(kind)), row, 0)
            grid.addWidget(value, row, 1)
        grid.setColumnStretch(1, 1)

        self.buttons: dict[str, QPushButton] = {}
        actions, searches = FlowLayout(), FlowLayout()
        self._add_buttons(
            actions,
            ("add", tr("Add a folder…"), self.add_folder),
            ("scan", tr("Scan"), self.scan),
            ("suggest", tr("Suggest what to keep"), self.suggest),
        )
        self._add_buttons(  # a row of their own, which wraps when the window is narrow
            searches,
            ("exact", find_button_text(EXACT), self.find_exact),
            ("similar", find_button_text(SIMILAR), self.find_similar),
            ("bursts", find_button_text(BURST), self.find_bursts),
            ("videos", find_button_text(SIMILAR_VIDEO), self.find_videos),
            ("clips", find_button_text(VIDEO_CLIP), self.find_clips),
            ("sounds", find_button_text(SIMILAR_AUDIO), self.find_sounds),
        )
        self.buttons["sounds"].setToolTip(one_search_text())

        layout = QVBoxLayout(self)
        layout.addLayout(actions)
        layout.addLayout(searches)
        layout.addWidget(library_box)
        layout.addWidget(groups_box)
        layout.addStretch(1)
        worker.upgrading.connect(self.show_upgrading)

    def _add_buttons(self, row: FlowLayout, *buttons: tuple[str, str, Callable[[], None]]) -> None:
        for key, text, handler in buttons:
            button = QPushButton(text)
            button.setObjectName(f"action_{key}")
            button.clicked.connect(handler)
            self.buttons[key] = button
            row.addWidget(button)

    # --- reading ---

    def show_upgrading(self) -> None:
        """Why there is nothing to see yet, the first time a new version opens a library."""
        self.files_label.setText(
            tr("Upgrading the library to this version. This happens once and may take a minute.")
        )

    def refresh(self) -> None:
        self._worker.submit(
            tr("Reading the library"), read_snapshot, on_done=self.show_snapshot, quiet=True
        )

    def show_snapshot(self, snapshot: object) -> None:
        if not isinstance(snapshot, Snapshot):
            return
        self.snapshot = snapshot
        stats = snapshot.stats
        self.library_label.setText(tr("Library folder: {path}", path=stats.directory))
        self.files_label.setText(
            tr(
                "{count} {count:file|files}, {size}",
                count=stats.present_files,
                size=human_size(stats.present_bytes),
            )
        )
        last = stats.last_scan
        self.scan_label.setText(
            tr("Last scan: {time}", time=when(None if last is None else last.started_at))
        )
        if stats.roots:
            lines = [isolate_in_rtl(root.path) for root in stats.roots]
            self.roots_label.setText(tr("Folders:") + "\n" + "\n".join(lines))
        else:
            self.roots_label.setText(tr("No folders yet. Add one to start."))
        for count in snapshot.counts:
            label = self.kind_labels.get(count.kind)
            if label is None:
                continue
            if count.searched_at is None:
                label.setText(tr("not searched yet"))
            elif count.gone and not count.groups:
                label.setText(tr("nothing left; a new search may find more"))
            elif count.kind == AUDIO_TAGS:  # nothing is freed by a hint
                label.setText(
                    tr(
                        "{groups} {groups:group, only a hint|groups, only hints}",
                        groups=count.groups,
                    )
                )
            else:
                label.setText(
                    tr(
                        "{groups} {groups:group|groups}, {size} to free",
                        groups=count.groups,
                        size=human_size(count.reclaimable_bytes),
                    )
                )

    # --- jobs ---

    def add_folder(self) -> None:
        chosen = self.choose_folder(self)
        if not chosen:
            return
        folder = Path(chosen)
        self._worker.submit(
            tr("Adding {folder}", folder=folder.name or folder),
            lambda library, _job: library.add_root(folder),
        )

    def scan(self) -> None:
        self._worker.submit(tr("Scanning"), lambda library, job: library.scan(job=job))

    def find_kind(self, kind: str) -> None:
        """Find the groups of ``kind``, as a job."""
        self._worker.submit(find_label(kind), find_work(kind))

    def find_exact(self) -> None:
        self.find_kind(EXACT)

    def find_similar(self) -> None:
        self.find_kind(SIMILAR)

    def find_bursts(self) -> None:
        self.find_kind(BURST)

    def find_videos(self) -> None:
        self.find_kind(SIMILAR_VIDEO)

    def find_clips(self) -> None:
        self.find_kind(VIDEO_CLIP)

    def find_sounds(self) -> None:
        self.find_kind(SIMILAR_AUDIO)

    def suggest(self) -> None:
        def work(library: Library, job: JobContext) -> None:
            for count in read_snapshot(library, job).counts:
                if count.searched_at is not None:
                    library.suggest(count.kind, job)

        self._worker.submit(tr("Suggesting what to keep"), work)
