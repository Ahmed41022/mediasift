"""The Import page: copy the new files of a card or folder into the library, with a preview.

``ImportPage(worker)`` has ``refresh()`` like the other pages. ``choose_source``,
``choose_target`` and ``confirm`` are callables a test can replace, as on the Organize page.
"""

from mediasift.gui.importing.page import ImportPage

__all__ = ["ImportPage"]
