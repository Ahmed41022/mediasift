"""Which phones may use the phone page: the code on the PC's screen, and what it is changed for.

A code of eight characters pairs one phone and is good for five minutes and four mistakes; the
fifth makes it void. For it the phone gets a random token, of which only the SHA-256 is kept
here, in memory. Nothing in this module knows about sockets, and the clock and the source of
random bytes are given, so tests need not wait.

Everything kept is bounded: one code, the times of the last few tries (of all phones together,
so that many addresses cannot fill the memory), and one entry for each code that was used.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from mediasift.web.decisions import History
from mediasift.web.errors import Refused

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
"""32 characters without 0, 1, I and O, which are mistaken for one another."""
CODE_LENGTH = 8
CODE_SECONDS = 5 * 60.0
WRONG_TRIES = 5

TRIES = 10
TRIES_SECONDS = 60.0
"""At most this many codes are looked at in this time, whoever sends them."""

TOKEN_BYTES = 32
LONGEST_SECONDS = 12 * 3600.0
UNUSED_SECONDS = 2 * 3600.0
NAME_LENGTH = 40

_KNOWN_PHONES = ("iPhone", "iPad", "Android", "Windows", "Macintosh", "Linux")
_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9 ._/-]+")


@dataclass(frozen=True, slots=True)
class PairingCode:
    """The code the PC shows. ``link`` is what the QR code holds."""

    text: str
    link: str
    seconds: float


@dataclass(frozen=True, slots=True)
class PairedPhone:
    """A phone that may use the page. ``id`` is neither its token nor made from it."""

    id: str
    name: str
    address: str
    paired_at: datetime
    last_seen: datetime


@dataclass(eq=False, slots=True)
class Session:
    """A paired phone, as the server knows it. ``history`` goes away with it."""

    phone: PairedPhone
    began: float
    used: float
    history: History = field(default_factory=History)


@dataclass(slots=True)
class _Code:
    text: str
    ends: float
    wrong: int = 0


class CodeVoided(Refused):
    """The try that made the code void: the PC should say so."""

    def __init__(self) -> None:
        super().__init__("code_void")


def steady_clock() -> float:
    """Seconds that only go forward, also while the computer sleeps.

    ``time.monotonic`` stands still during sleep on Linux, which would keep a phone paired for
    days on a laptop.
    """
    if sys.platform == "linux":
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def utc_now() -> datetime:
    return datetime.now(UTC)


def phone_name(user_agent: str) -> str:
    """A short name for a phone, from what its browser says about itself."""
    for name in _KNOWN_PHONES:
        if name in user_agent:
            return "Mac" if name == "Macintosh" else name
    cleaned = " ".join(_NAME_CHARACTERS.sub(" ", user_agent).split())
    return cleaned[:NAME_LENGTH].strip() or "Phone"


def plain_code(text: str) -> str:
    """A code as it is compared: upper case, without dashes and spaces."""
    return "".join(char for char in text.upper() if char != "-" and not char.isspace())


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()


class Pairing:
    """The code that is good now and the phones that are paired. For any thread."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = steady_clock,
        now: Callable[[], datetime] = utc_now,
        random_bytes: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        self._clock = clock
        self._now = now
        self._random = random_bytes
        self._lock = threading.Lock()
        self._latest = clock()
        self._code: _Code | None = None
        self._tries: deque[float] = deque(maxlen=TRIES)
        self._sessions: dict[bytes, Session] = {}
        self._used = self._latest

    def _time(self) -> float:
        """The clock, but never earlier than it was before."""
        self._latest = max(self._latest, self._clock())
        return self._latest

    # --- the code ---

    def new_code(self) -> tuple[str, float]:
        """A new code and how long it is good. The earlier one is void from now on."""
        letters = "".join(ALPHABET[byte % len(ALPHABET)] for byte in self._random(CODE_LENGTH))
        half = CODE_LENGTH // 2
        with self._lock:
            self._code = _Code(f"{letters[:half]}-{letters[half:]}", self._time() + CODE_SECONDS)
            return self._code.text, CODE_SECONDS

    def code(self) -> tuple[str, float] | None:
        """The code and the seconds it is still good, or None when there is none."""
        with self._lock:
            now = self._time()
            code = self._good_code(now)
            return None if code is None else (code.text, code.ends - now)

    def _good_code(self, now: float) -> _Code | None:
        if self._code is not None and now >= self._code.ends:
            self._code = None
        return self._code

    def pair(self, code: str, *, name: str, address: str) -> tuple[str, PairedPhone]:
        """Change ``code`` for a token. Raises ``Refused``.

        Everything happens under one lock, so of many tries at once no more than
        ``WRONG_TRIES`` are ever compared with the same code, and only one can use it.
        """
        with self._lock:
            now = self._time()
            good = self._good_code(now)
            if good is None:
                raise Refused("code_void")
            if len(self._tries) == TRIES and now - self._tries[0] < TRIES_SECONDS:
                raise Refused("too_many")
            self._tries.append(now)
            if not hmac.compare_digest(_digest(plain_code(code)), _digest(plain_code(good.text))):
                good.wrong += 1
                if good.wrong < WRONG_TRIES:
                    raise Refused("wrong_code")
                self._code = None
                raise CodeVoided
            self._code = None
            return self._add_phone(now, name, address)

    def _add_phone(self, now: float, name: str, address: str) -> tuple[str, PairedPhone]:
        token = self._random(TOKEN_BYTES).hex()
        moment = self._now()
        phone = PairedPhone(self._random(8).hex(), name, address, moment, moment)
        self._sessions[_digest(token)] = Session(phone, now, now)
        self._used = now
        return token, phone

    # --- the phones ---

    def session(self, token: str, address: str) -> Session | None:
        """The phone a token belongs to, which counts as used now; None for any other token.

        A token is good only from the address its phone was paired from. Nothing here is
        encrypted, so another device could copy it out of the air: that alone is not enough.
        A phone that gets a new address has to be paired again.
        """
        with self._lock:
            now = self._time()
            self._drop_old(now)
            session = self._sessions.get(_digest(token))
            if session is None or session.phone.address != address:
                return None
            session.used = self._used = now
            session.phone = replace(session.phone, last_seen=self._now())
            return session

    def is_paired(self, session: Session) -> bool:
        """Whether a phone that was let in is still welcome. Does not count as use."""
        with self._lock:
            self._drop_old(self._time())
            return any(known is session for known in self._sessions.values())

    def phones(self) -> tuple[PairedPhone, ...]:
        """The paired phones, the first one first."""
        with self._lock:
            self._drop_old(self._time())
            return tuple(session.phone for session in self._sessions.values())

    def forget(self, phone_id: str) -> bool:
        """Its token is worth nothing from now on. False when there is no such phone."""
        with self._lock:
            before = len(self._sessions)
            self._sessions = {
                digest: session
                for digest, session in self._sessions.items()
                if session.phone.id != phone_id
            }
            return len(self._sessions) < before

    def forget_everything(self) -> None:
        with self._lock:
            self._code = None
            self._sessions.clear()

    def idle_seconds(self) -> float:
        """Since the last request of a paired phone, or since the beginning."""
        with self._lock:
            return self._time() - self._used

    def _drop_old(self, now: float) -> None:
        old = [
            digest
            for digest, session in self._sessions.items()
            if now - session.began >= LONGEST_SECONDS or now - session.used >= UNUSED_SECONDS
        ]
        for digest in old:
            del self._sessions[digest]
