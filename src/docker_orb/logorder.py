"""
Putting log lines from several sources in the right order, once each.

merge_by_time() orders a dump; ResumePoint lets a dropped stream reconnect
without repeating, or skipping, what it already showed.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .models import LogLine

_BEFORE_EVERYTHING = datetime.min.replace(tzinfo=timezone.utc)


def merge_by_time(sources: list[list[LogLine]]) -> list[LogLine]:
    """
    Interleave each source's lines by the time they were logged.

    A source's own lines never change order relative to each other: a line
    with no timestamp, or one slightly older than its predecessor, is placed
    with the line before it.
    """
    keyed: list[tuple[datetime, LogLine]] = []
    for lines in sources:
        latest = _BEFORE_EVERYTHING
        for line in lines:
            if line.log_timestamp is not None and line.log_timestamp > latest:
                latest = line.log_timestamp
            keyed.append((latest, line))
    keyed.sort(key=lambda pair: pair[0])
    return [line for _, line in keyed]


class ResumePoint:
    """
    Remembers how far one stream got.

    Reconnecting asks for everything from `after` onwards, which includes the
    lines already shown at that exact moment (and, where the server rounds the
    time down, some just before it). accept() says which lines are new.
    """

    def __init__(self) -> None:
        self.after: datetime | None = None
        self._seen_at_after = 0
        self._to_skip = 0
        self._replaying = False

    def reconnecting(self) -> None:
        self._replaying = self.after is not None
        self._to_skip = self._seen_at_after

    def accept(self, line: LogLine) -> bool:
        ts = line.log_timestamp
        if ts is None:
            return True
        if self._replaying:
            if ts < self.after:
                return False
            if ts == self.after and self._to_skip:
                self._to_skip -= 1
                return False
            self._replaying = False
        if self.after is None or ts > self.after:
            self.after = ts
            self._seen_at_after = 1
        elif ts == self.after:
            self._seen_at_after += 1
        return True
