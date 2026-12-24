"""What a phone may change: the decisions about the files of one group, and nothing else.

``decide`` and ``undo`` run on the thread that owns the writing library. Each looks at the group
as it is at that moment, checks, and writes in one piece of work, so nothing can come between.

A phone takes back its own decisions only. ``Library.restore_decisions`` puts a whole group back
as it was, which would also wipe out what was decided on the PC since. So a file whose decision
is no longer the one this phone made keeps the one it has.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from mediasift.api import (
    GroupInfo,
    Library,
    LibraryBusy,
    LibraryError,
    MemberInfo,
    choices_to_keep_only,
    leaves_nothing,
)
from mediasift.web.errors import Refused

HISTORY = 50


@dataclass(frozen=True, slots=True)
class _Mark:
    """A decision about one file, as it is stored. No decision is None."""

    choice: str | None
    by: str | None
    reason: str

    @classmethod
    def of(cls, member: MemberInfo) -> _Mark:
        return cls(member.decision, member.decided_by, member.reason)


@dataclass(frozen=True, slots=True, eq=False)
class Step:
    """One decision of a phone: the files it was about, before and after it."""

    group_id: int
    before: Mapping[int, _Mark]
    after: Mapping[int, _Mark]


class History:
    """The last decisions of one phone, the newest last. For any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._steps: deque[Step] = deque(maxlen=HISTORY)

    def add(self, step: Step) -> None:
        with self._lock:
            self._steps.append(step)

    def last(self, group_id: int) -> Step | None:
        with self._lock:
            return next((s for s in reversed(self._steps) if s.group_id == group_id), None)

    def drop(self, step: Step) -> None:
        with self._lock:
            if step in self._steps:
                self._steps.remove(step)

    def __contains__(self, group_id: int) -> bool:
        return self.last(group_id) is not None


@dataclass(frozen=True, slots=True)
class Wish:
    """What a phone asks for: choices by file id, or one file to keep instead of the others."""

    choices: Mapping[int, str]
    keep: int | None = None


def find_group(library: Library, group_id: int) -> GroupInfo:
    """The group as it is now. ``Refused("not_found")`` when a search has replaced it."""
    try:
        return library.group(group_id)
    except LibraryBusy:
        raise
    except LibraryError:
        raise Refused("not_found") from None


def decide(library: Library, group_id: int, wish: Wish, history: History) -> GroupInfo:
    """Write the decision and remember how to take it back. All of it, or nothing."""
    group = find_group(library, group_id)
    members = {member.file_id for member in group.members}
    asked = wish.choices.keys() if wish.keep is None else {wish.keep}
    if not asked <= members:
        raise Refused("not_found")
    choices = wish.choices if wish.keep is None else choices_to_keep_only(group, wish.keep)
    if leaves_nothing(group, choices):
        raise Refused("bad_request")  # the window refuses this too
    decided = library.decide_many(group_id, choices)
    history.add(Step(group_id, _marks(group, choices), _marks(decided, choices)))
    return decided


def undo(library: Library, group_id: int, history: History) -> GroupInfo:
    """Take back the last decision of this phone about the group."""
    step = history.last(group_id)
    if step is None:
        raise Refused("not_found")
    try:
        group = find_group(library, group_id)
    except Refused:
        history.drop(step)  # numbers of groups are never used again
        raise
    own = [m.file_id for m in group.members if _Mark.of(m) == step.after.get(m.file_id)]
    if not own:
        history.drop(step)
        raise Refused("not_found")
    earlier = _with_marks(group, {file_id: step.before[file_id] for file_id in own})
    if len(own) < len(step.after) and leaves_nothing(earlier, {}):
        raise Refused("bad_request")  # with what was decided since, nothing would be kept
    restored = library.restore_decisions(earlier)
    history.drop(step)
    return restored


def still_welcome(paired: Callable[[], bool]) -> None:
    """A phone that was disconnected while its decision waited may not write any more."""
    if not paired():
        raise Refused("not_paired")


def _marks(group: GroupInfo, about: Mapping[int, str]) -> dict[int, _Mark]:
    return {m.file_id: _Mark.of(m) for m in group.members if m.file_id in about}


def _with_marks(group: GroupInfo, marks: Mapping[int, _Mark]) -> GroupInfo:
    def member(info: MemberInfo) -> MemberInfo:
        mark = marks.get(info.file_id)
        if mark is None:
            return info
        return replace(info, decision=mark.choice, decided_by=mark.by, reason=mark.reason)

    return replace(group, members=tuple(member(info) for info in group.members))
