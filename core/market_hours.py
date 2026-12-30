"""New York clock and the hours in which the MT5 gold feed is expected (no tz database needed).

US daylight saving: 2nd Sunday of March 07:00 UTC to 1st Sunday of November 06:00 UTC (ET = UTC-4), else UTC-5.
Feed hours: quotes stop at 16:58 ET and the market reopens at 18:00 ET every day (first ticks ~18:05-18:10 ET).
Until the V3 package the server only accepted quotes again at ~19:00 ET (it waited for a fresh closed H1 bar); V3
accepts them from the reopen. The week ends Friday 16:58 ET; Sunday is counted from 21:00 ET (conservative, so a
weekend price gap is never mistaken for a feed hole). The dashboard alert uses the same daily rule.
"""
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


def _nth_sunday(year, month, n):
    d = datetime(year, month, 1, tzinfo=UTC)
    first = d + timedelta(days=(6 - d.weekday()) % 7)
    return first + timedelta(days=7 * (n - 1))


def ny_offset_seconds(t):
    """UTC offset of New York (seconds, negative) at unix time t."""
    y = datetime.fromtimestamp(t, UTC).year
    start = (_nth_sunday(y, 3, 2) + timedelta(hours=7)).timestamp()
    end = (_nth_sunday(y, 11, 1) + timedelta(hours=6)).timestamp()
    return -4 * 3600 if start <= t < end else -5 * 3600


def ny_clock(t):
    """New York wall clock as a naive datetime."""
    return datetime.fromtimestamp(t + ny_offset_seconds(t), UTC).replace(tzinfo=None)


def ny_trading_day(t):
    """Trading day id (ISO date of the session END): a session runs 17:00 ET -> 17:00 ET next day."""
    return (ny_clock(t) + timedelta(hours=7)).date().isoformat()


def ny_time_on_day(day, hour, minute):
    """Unix time of hh:mm ET on the ET calendar date `day` (ISO), correct across DST changes."""
    d = datetime.fromisoformat(day).replace(hour=hour, minute=minute, tzinfo=UTC)
    guess = d.timestamp() + 5 * 3600
    return d.timestamp() - ny_offset_seconds(guess)


def feed_expected(t):
    ny = ny_clock(t)
    minute = ny.hour * 60 + ny.minute
    if ny.weekday() == 5:
        return False
    if ny.weekday() == 6:
        return minute >= 21 * 60
    if ny.weekday() == 4 and minute >= 16 * 60 + 55:
        return False
    return not (16 * 60 + 55 <= minute < 18 * 60 + 5)


def expected_feed_seconds(a, b, step=60):
    """Seconds between a and b in which quotes should have arrived (minute resolution)."""
    if b <= a:
        return 0
    n, t = 0, a
    while t < b:
        if feed_expected(t):
            n += min(step, b - t)
        t += step
    return n
