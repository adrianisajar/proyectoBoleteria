import os
from datetime import UTC, datetime, timedelta


def _parse_tz_offset() -> timedelta:
    """Parse TZ_OFFSET ('-5', '-5:30') into a timedelta; fall back to -5h on bad input."""
    raw = (os.environ.get("TZ_OFFSET") or "-5").strip()
    try:
        if ":" in raw:
            hours_part, _, minutes_part = raw.partition(":")
            hours = int(hours_part)
            minutes = abs(int(minutes_part))
            sign = -1 if hours < 0 or raw.startswith("-") else 1
            return timedelta(hours=abs(hours), minutes=minutes) * sign
        return timedelta(hours=int(raw))
    except ValueError:
        return timedelta(hours=-5)


TIMEZONE_OFFSET = _parse_tz_offset()


def now_local() -> datetime:
    """Return current local naive datetime (UTC + TZ_OFFSET)."""
    return (datetime.now(UTC) + TIMEZONE_OFFSET).replace(tzinfo=None)
