"""Side-by-side view of the files of one group.

``CompareView(worker)`` with ``show_group(group)`` (the contract from 4.1), one pane per
member zoomed and panned together, and a table of the metadata that differs. See ``view``.
``VideoCompareView`` does the same for videos, played in step on one timeline (``video``),
and ``AudioCompareView`` for sound files, played in turn on one timeline (``audio``).
"""

from __future__ import annotations

from mediasift.gui.compare.audio import AudioCompareView
from mediasift.gui.compare.video import VideoCompareView
from mediasift.gui.compare.view import PREVIEW_SIDE, CompareView
from mediasift.gui.compare.viewstate import ViewState

__all__ = ["PREVIEW_SIDE", "AudioCompareView", "CompareView", "VideoCompareView", "ViewState"]
