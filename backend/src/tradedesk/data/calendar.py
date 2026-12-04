"""US equity trading calendar (NYSE/Nasdaq regular sessions).

Rule-based, so it needs no network and covers future years. Holidays follow the
NYSE rules in force since 1994 (Juneteenth from 2022) plus one-off closures.
Early closes (13:00 ET) are not modelled: daily bars are unaffected, and hourly
bars end at the hour boundary anyway.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from functools import cache

from tradedesk.core.clock import NEW_YORK

SESSION_OPEN = time(9, 30)
SESSION_CLOSE = time(16, 0)

# Unscheduled full-day closures (national mourning, weather, 9/11).
SPECIAL_CLOSURES = frozenset({
    date(1994, 4, 27),   # President Nixon
    date(2001, 9, 11), date(2001, 9, 12), date(2001, 9, 13), date(2001, 9, 14),
    date(2004, 6, 11),   # President Reagan
    date(2007, 1, 2),    # President Ford
    date(2012, 10, 29), date(2012, 10, 30),  # Hurricane Sandy
    date(2018, 12, 5),   # President G. H. W. Bush
    date(2025, 1, 9),    # President Carter
})


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    weekday_shift = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * weekday_shift) // 451
    month, day = divmod(h + weekday_shift - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    """Saturday holidays move to Friday, Sunday holidays to Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@cache
def holidays(year: int) -> frozenset[date]:
    mon, thu = 0, 3
    days = {
        _nth_weekday(year, 1, mon, 3),        # Martin Luther King Jr. Day
        _nth_weekday(year, 2, mon, 3),        # Washington's Birthday
        _easter(year) - timedelta(days=2),    # Good Friday
        _last_weekday(year, 5, mon),          # Memorial Day
        _observed(date(year, 7, 4)),          # Independence Day
        _nth_weekday(year, 9, mon, 1),        # Labor Day
        _nth_weekday(year, 11, thu, 4),       # Thanksgiving
        _observed(date(year, 12, 25)),        # Christmas
    }
    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:  # NYSE does not close the Friday before a Saturday New Year
        days.add(_observed(new_year))
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))  # Juneteenth
    days.update(d for d in SPECIAL_CLOSURES if d.year == year)
    return frozenset(d for d in days if d.year == year)


class UsEquityCalendar:
    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in holidays(d.year)

    def trading_days(self, start: date, end: date) -> list[date]:
        """Trading days from start to end, both inclusive."""
        out, d = [], start
        while d <= end:
            if self.is_trading_day(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def previous_trading_day(self, d: date) -> date:
        d -= timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d

    def next_trading_day(self, d: date) -> date:
        d += timedelta(days=1)
        while not self.is_trading_day(d):
            d += timedelta(days=1)
        return d

    def session_close(self, d: date) -> datetime:
        """16:00 New York on `d`, in UTC. Daily bars are timestamped with this."""
        return datetime.combine(d, SESSION_CLOSE, tzinfo=NEW_YORK).astimezone(UTC)

    def last_completed_session(self, now: datetime, settle_minutes: int = 30) -> date:
        """Most recent session whose close was at least `settle_minutes` before `now`."""
        d = now.astimezone(NEW_YORK).date()
        if not self.is_trading_day(d):
            d = self.previous_trading_day(d)
        if now < self.session_close(d) + timedelta(minutes=settle_minutes):
            d = self.previous_trading_day(d)
        return d


def session_date(ts: datetime) -> date:
    """The New York calendar date of a bar timestamp."""
    return ts.astimezone(NEW_YORK).date()
