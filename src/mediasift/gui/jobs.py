"""The job panel: what is running, how far it got, and a way to stop it."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QPushButton, QWidget

from mediasift.api import Progress
from mediasift.gui.common import describe_error
from mediasift.gui.flow import WrapLabel
from mediasift.gui.i18n import tr
from mediasift.gui.worker import LibraryWorker

TITLE_WIDTH = 280


def stage_title(stage: str) -> str:
    """The name people read for a stage of a job.

    The library names its stages in plain English words for the logs ("full hashes"); the
    window says what happens, in the language in use. A stage not listed here is shown as
    the library names it.
    """
    titles = {
        "scan": tr("Looking through the folders"),
        "partial hashes": tr("Reading the start of each file"),
        "full hashes": tr("Reading whole files"),
        "checking": tr("Checking that the files did not change"),
        "grouping": tr("Making groups"),
        "image features": tr("Reading picture features"),
        "loading image features": tr("Loading picture features"),
        "comparing images": tr("Comparing pictures"),
        "finding bursts": tr("Finding bursts"),
        "video signatures": tr("Looking at the pictures of each video"),
        "loading video signatures": tr("Loading what is known of the videos"),
        "audio fingerprints": tr("Listening to the sound of each file"),
        "comparing videos": tr("Comparing videos"),
        "comparing sound": tr("Comparing the sound of videos"),
        "grouping videos": tr("Making groups"),
        "finding clips": tr("Finding clips"),
        "grouping clips": tr("Making groups"),
        "indexing sound": tr("Preparing the sounds to be compared"),
        "comparing sound files": tr("Comparing sound files"),
        "grouping sound files": tr("Making groups"),
        "grouping voice notes": tr("Making groups"),
        "comparing tags": tr("Comparing tags"),
        "checking tags": tr("Checking the tags"),
        "looking for tags to fix": tr("Looking for tags to fix"),
        "fixing tags": tr("Fixing tags"),
        "planning": tr("Working out the new places"),
        "organizing": tr("Moving the files"),
        "looking": tr("Looking through the folders"),
        "comparing": tr("Comparing with the library"),
        "importing": tr("Copying the files"),
        "reading dates": tr("Reading the details of the files"),
        "image quality": tr("Measuring picture quality"),
        "video detail": tr("Looking for enlarged videos"),
        "sound quality": tr("Measuring sound quality"),
        "choosing keepers": tr("Choosing the files to keep"),
        "trying the rules": tr("Trying the rules"),
        "removing": tr("Moving the files"),
        "restoring": tr("Bringing the files back"),
    }
    return titles.get(stage, stage)


class JobPanel(QWidget):
    """Shows the running job of a worker, with a Cancel button."""

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("jobPanel")
        self._worker = worker
        self._running: int | None = None
        self.title = WrapLabel(tr("Ready"))
        self.title.setObjectName("jobTitle")
        self.bar = QProgressBar()
        self.bar.setObjectName("jobProgress")
        self.bar.setTextVisible(False)
        self.detail = WrapLabel()
        self.detail.setObjectName("jobDetail")
        self.cancel_button = QPushButton(tr("Cancel"))
        self.cancel_button.setObjectName("jobCancel")
        self.cancel_button.clicked.connect(self._cancel)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.addWidget(self.title)
        layout.addWidget(self.bar, 1)
        layout.addWidget(self.detail, 2)
        layout.addWidget(self.cancel_button)
        worker.job_started.connect(self._started)
        worker.job_progress.connect(self._progress)
        worker.job_finished.connect(self._finished)
        self._idle(tr("Ready"))

    def _idle(self, text: str) -> None:
        self._running = None
        self._show_job(text)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.bar.setVisible(False)
        self.cancel_button.setEnabled(False)

    def _show_job(self, label: str) -> None:
        """A short name stays on one line; only a long one, such as a folder's, wraps."""
        self.title.setText(label)
        width = self.title.fontMetrics().horizontalAdvance(label) + 1
        self.title.setMinimumWidth(min(width, TITLE_WIDTH))

    def _started(self, task_id: int, label: str) -> None:
        self._running = task_id
        self._show_job(label)
        self.detail.setText("")
        self.bar.setVisible(True)
        self.bar.setRange(0, 0)  # busy until a total is known
        self.cancel_button.setEnabled(True)

    def _progress(self, task_id: int, progress: object) -> None:
        if task_id != self._running or not isinstance(progress, Progress):
            return
        if progress.total:
            self.bar.setRange(0, progress.total)
            self.bar.setValue(min(progress.done, progress.total))
            counts = tr("{done} of {total}", done=progress.done, total=progress.total)
        else:
            self.bar.setRange(0, 0)
            counts = tr("{done} done", done=progress.done)
        self.detail.setText(
            tr("{subject}: {detail}", subject=stage_title(progress.stage), detail=counts)
        )

    def _finished(self, task_id: int, error: object) -> None:
        if task_id != self._running:
            return
        if isinstance(error, BaseException):
            self.detail.setText(describe_error(error))
        else:
            self.detail.setText(tr("Finished."))
        self._idle(tr("Working") if self._worker.busy else tr("Ready"))

    def _cancel(self) -> None:
        self.cancel_button.setEnabled(False)
        self.detail.setText(tr("Stopping…"))
        self._worker.cancel()
