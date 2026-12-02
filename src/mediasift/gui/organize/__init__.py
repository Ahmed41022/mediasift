"""The Organize page: move files into dated folders from a name template, with a preview.

``OrganizePage(worker)`` has ``refresh()`` like the other pages. ``choose_folder`` and
``confirm`` are callables a test can replace, as on the Overview and the review pages.
"""

from mediasift.gui.organize.page import OrganizePage

__all__ = ["OrganizePage"]
