"""Helpers shared by the Junos parsers."""

import ipaddress
import re

BGP_NOT_RUNNING = "BGP is not running"

PROMPT_RE = re.compile(r"^(\S+@\S+[>#%]|\{.*\})")
"""A CLI prompt line (``user@host> ...``) or a ``{master}`` banner."""

_LONG_UNITS_RE = re.compile(r"^(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?$")


def parse_duration(text: str) -> int | None:
    """Convert a Junos elapsed time to seconds.

    Understands ``38``, ``1:12``, ``3:41:07``, ``4d 8:20:16``,
    ``6w3d 4:12:55`` and ``28w4d21h``. Returns None for anything else.
    """
    parts = text.split()
    if not parts or len(parts) > 2:
        return None
    seconds = 0
    clock = parts[-1]
    if re.fullmatch(r"\d+(:\d+){0,2}", clock):
        for field in clock.split(":"):
            seconds = seconds * 60 + int(field)
        parts = parts[:-1]
    if len(parts) > 1:
        return None
    if parts:
        match = _LONG_UNITS_RE.match(parts[0])
        if match is None or not any(match.groups()):
            return None
        weeks, days, hours = (int(g) if g else 0 for g in match.groups())
        seconds += ((weeks * 7 + days) * 24 + hours) * 3600
    return seconds


def is_ip_address(token: str) -> bool:
    """Return True if ``token`` is an IPv4 or IPv6 address."""
    try:
        ipaddress.ip_address(token)
    except ValueError:
        return False
    return True


def parse_age(text: str) -> int | None:
    """Convert the age Junos prints after a timestamp to seconds.

    This is the text inside ``(... ago)`` on lines such as ``Last flapped``.
    With weeks or days the clock is hours:minutes (``2w5d 03:12``); on its
    own it is hours:minutes:seconds (``00:14:52``). Returns None for
    anything else.
    """
    parts = text.split()
    if len(parts) == 2 and re.fullmatch(r"\d+:\d+", parts[1]):
        days = parse_duration(parts[0])
        clock = parse_duration(parts[1])  # Read as m:s, so scale to h:m.
        return None if days is None or clock is None else days + clock * 60
    return parse_duration(text)
