"""The phone page: a web server in the local network, off until it is switched on.

A paired phone sees groups, reduced pictures and details, and may decide which files to keep.
It can do nothing else: nothing is moved, searched or changed from here (``routes.ROUTES`` is
the whole list).
"""

from mediasift.web.auth import PairedPhone, PairingCode
from mediasift.web.server import PhoneServer, PhoneServerError
from mediasift.web.waiting import Write

__all__ = ["PairedPhone", "PairingCode", "PhoneServer", "PhoneServerError", "Write"]
