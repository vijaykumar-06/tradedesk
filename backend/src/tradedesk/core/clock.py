"""Injectable clock so tests can control time."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


class Clock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def trading_day(self) -> date:
        """Current US/Eastern calendar date, used for daily limits."""
        return self.now().astimezone(NEW_YORK).date()


class FixedClock(Clock):
    def __init__(self, at: datetime) -> None:
        self._at = at

    def now(self) -> datetime:
        return self._at

    def advance(self, **kwargs: float) -> None:
        from datetime import timedelta

        self._at = self._at + timedelta(**kwargs)
