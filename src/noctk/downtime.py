"""Outage length: how long from a start time to an end time, or to now.

``noctk downtime --start "DD/MM/YYYY HH:MM" [--end ...] [--tz ZONE]`` reads
both times as wall-clock times in ZONE (default: ``timezone`` from the
config, else UTC) and prints the time between them, such as ``4h35m`` or
``2d 3h10m``. Without ``--end`` it measures up to the current time.

The length is worked out in UTC, so an outage across midnight, a month or
year end, or a daylight saving change comes out right. Seconds are dropped,
never rounded up: an outage is reported as at least the time shown.

A local time that a clock change skipped (02:30 on a spring-forward night)
is refused. A local time that happens twice (01:30 on a fall-back night) is
taken as the first of the two.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TIME_FORMAT = "%d/%m/%Y %H:%M"
_TIME_SHAPE = re.compile(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}")


class DowntimeError(ValueError):
    """A start, end or time zone that cannot be used; the message says why."""


def utc_now() -> datetime:
    """The current time, in UTC. Tests replace it; see outage_length."""
    return datetime.now(UTC)


def load_zone(name: str) -> ZoneInfo:
    """Return the IANA time zone ``name``, such as ``Africa/Lagos``.

    Names are case-sensitive, as in the time zone database. Raises
    DowntimeError for a name the database does not have.
    """
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise DowntimeError(
            f"unknown time zone {name!r} (use an IANA name such as Africa/Lagos)"
        ) from None


def parse_local(value: str, zone: ZoneInfo, name: str) -> datetime:
    """Read ``DD/MM/YYYY HH:MM`` as a wall-clock time in ``zone``.

    ``name`` (``--start``, ``--end``) starts every error message. Raises
    DowntimeError for the wrong shape, a date or time that does not exist,
    or a local time a clock change skipped.
    """
    if not _TIME_SHAPE.fullmatch(value):
        raise DowntimeError(f"{name}: {value!r} is not DD/MM/YYYY HH:MM")
    try:
        naive = datetime.strptime(value, TIME_FORMAT)
    except ValueError:
        raise DowntimeError(f"{name}: {value!r} is not a real date and time") from None
    local = naive.replace(tzinfo=zone)
    # A skipped time does not survive a trip through UTC and back.
    if local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive:
        raise DowntimeError(
            f"{name}: {value} does not exist in {zone.key} (the clocks skipped it)"
        )
    return local


def outage_length(
    start: str,
    end: str | None,
    zone_name: str,
    now: Callable[[], datetime] | None = None,
) -> timedelta:
    """The time from ``start`` to ``end``, both ``DD/MM/YYYY HH:MM`` in the zone.

    With ``end=None`` the end is ``now()``, which must return an aware
    datetime; it defaults to utc_now, looked up when called. Raises
    DowntimeError for a bad zone or time, or a start after the end.
    """
    zone = load_zone(zone_name)
    began = parse_local(start, zone, "--start")
    if end is not None:
        ended = parse_local(end, zone, "--end")
        if began > ended:
            raise DowntimeError(f"--start {start} is after --end {end}")
    else:
        ended = (now or utc_now)()
        if ended.tzinfo is None:
            raise ValueError("now() must return a time zone aware datetime")
        if began > ended:
            shown = ended.astimezone(zone).strftime(TIME_FORMAT)
            raise DowntimeError(
                f"--start {start} is after the current time ({shown} {zone.key})"
            )
    # Subtract in UTC: two times in the same zone subtract as wall-clock
    # times, which is an hour off across a daylight saving change.
    return ended.astimezone(UTC) - began.astimezone(UTC)


def format_length(length: timedelta) -> str:
    """``4h35m``, ``0h05m``, ``2d 3h10m``; whole minutes, seconds dropped."""
    minutes = int(length.total_seconds()) // 60
    if minutes < 0:
        raise ValueError(f"negative length {length}")
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours}h{minutes:02d}m"
    return f"{days}d {clock}" if days else clock


def downtime(
    start: str,
    end: str | None,
    zone_name: str,
    now: Callable[[], datetime] | None = None,
) -> str:
    """outage_length, formatted by format_length."""
    return format_length(outage_length(start, end, zone_name, now))
