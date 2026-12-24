"""What a request can be refused with. A phone is told one of these words and nothing else."""

from __future__ import annotations

STATUS = {
    "bad_request": 400,
    "not_paired": 401,
    "forbidden": 403,
    "wrong_code": 403,
    "code_void": 403,
    "not_found": 404,
    "no_picture": 404,
    "too_large": 413,
    "too_many": 429,
    "failed": 500,
    "busy": 503,
}
"""Every error the phone page can be answered with, and its HTTP status."""


class Refused(Exception):
    """A request that is answered with an error. ``code`` is a key of ``STATUS``.

    It carries no other text on purpose: a message could hold a path.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
        self.status = STATUS[code]


class Dropped(Exception):
    """Nobody is there to answer any more, or the server stops: the connection is closed."""
