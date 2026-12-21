"""Parser for Junos ``show bgp neighbor``.

The output is one block per neighbor, each starting with a ``Peer:`` line.
Which lines a block holds depends on the session state and the Junos
release, so every field except the address is optional: a line that is
missing leaves its field as None, and lines the parser does not know are
ignored.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from noctk.junos import BGP_NOT_RUNNING, is_ip_address, parse_duration
from noctk.registry import ParseError, register
from noctk.render import format_table

_PEER_RE = re.compile(
    r"^\s*Peer:\s+(\S+)(?:\s+AS\s+(\S+))?(?:\s+Local:\s+(\S+))?(?:\s+AS\s+(\S+))?"
)
_DESCRIPTION_RE = re.compile(r"^\s*Description:\s*(.*?)\s*$")
_GROUP_RE = re.compile(r"^\s*Group:\s*(\S+)(?:\s+Routing-Instance:\s*(\S+))?")
_TYPE_RE = re.compile(r"^\s*Type:\s*(\S+)(?:\s+State:\s*(\S+))?")
_LAST_STATE_RE = re.compile(r"^\s*Last State:\s*(\S+)(?:\s+Last Event:\s*(\S+))?")
_LAST_ERROR_RE = re.compile(r"^\s*Last Error:\s*(.*?)\s*$")
_HOLD_TIME_RE = re.compile(r"(?<!Active )\bHoldtime:\s*(\S+)")
_ACTIVE_HOLD_TIME_RE = re.compile(r"\bActive Holdtime:\s*(\S+)")
_KEEPALIVE_RE = re.compile(r"^\s*Keepalive Interval:\s*(\S+)")
_FLAPS_RE = re.compile(r"^\s*Number of flaps:\s*(\d+)")
_LAST_FLAP_EVENT_RE = re.compile(r"^\s*Last flap event:\s*(\S+)")
_PEER_ID_RE = re.compile(r"^\s*Peer ID:\s*(\S+)(?:\s+Local ID:\s*(\S+))?")
_ERROR_RE = re.compile(r"^\s*Error:\s*'(.*)'\s+Sent:\s*(\d+)\s+Recv:\s*(\d+)")
_TABLE_RE = re.compile(r"^(\s*)Table\s+(\S+)")
_TABLE_FIELD_RE = re.compile(
    r"^\s*(RIB State|Send state|Active prefixes|Received prefixes|"
    r"Accepted prefixes|Suppressed due to damping|Advertised prefixes):"
    r"\s*(.*?)\s*$"
)


@dataclass(frozen=True, slots=True)
class NeighborTable:
    """Prefix counts for one routing table of an established neighbor."""

    name: str
    rib_state: str | None = None
    send_state: str | None = None
    active: int | None = None
    received: int | None = None
    accepted: int | None = None
    suppressed: int | None = None
    advertised: int | None = None


@dataclass(frozen=True, slots=True)
class ErrorCount:
    """One ``Error: '...' Sent: n Recv: n`` line: notifications by error."""

    error: str
    sent: int
    received: int


@dataclass(frozen=True, slots=True)
class BgpNeighbor:
    address: str
    port: int | None = None
    peer_as: int | None = None
    local_address: str | None = None
    local_as: int | None = None
    description: str | None = None
    group: str | None = None
    routing_instance: str | None = None
    peer_type: str | None = None
    """``External`` or ``Internal``."""
    state: str | None = None
    last_state: str | None = None
    last_event: str | None = None
    last_error: str | None = None
    """None when the line is missing or Junos printed ``None``."""
    flaps: int | None = None
    last_flap_event: str | None = None
    errors: tuple[ErrorCount, ...] = ()
    hold_time: int | None = None
    """Configured hold time in seconds."""
    active_hold_time: int | None = None
    """Negotiated hold time in seconds; only present when the session is up."""
    keepalive_interval: int | None = None
    peer_id: str | None = None
    local_id: str | None = None
    tables: tuple[NeighborTable, ...] = ()
    """Per-table prefix counts. Empty unless the session is up."""


@dataclass(frozen=True, slots=True)
class BgpNeighborReport:
    neighbors: tuple[BgpNeighbor, ...]


def _find(lines: Sequence[str], pattern: re.Pattern[str]) -> tuple[str | None, ...]:
    """Return the groups of the first line that matches, else all None."""
    for line in lines:
        match = pattern.search(line)
        if match is not None:
            return match.groups()
    return (None,) * pattern.groups


def _int(text: str | None) -> int | None:
    return int(text) if text is not None and text.isdigit() else None


def _seconds(text: str | None) -> int | None:
    return None if text is None else parse_duration(text)


def _peer_address(line: str) -> str | None:
    """Return the neighbor address if ``line`` starts a neighbor block."""
    match = _PEER_RE.match(line)
    if match is None:
        return None
    address = match.group(1).partition("+")[0]
    return address if is_ip_address(address) else None


def looks_like_bgp_neighbor(text: str) -> bool:
    """True if ``text`` has a ``Peer: <address> AS ...`` line.

    A cheap check for telling outputs apart; it does not parse.
    """
    return any(_peer_address(line) is not None for line in text.splitlines())


def _parse_tables(lines: Sequence[str]) -> tuple[NeighborTable, ...]:
    tables: list[NeighborTable] = []
    name: str | None = None
    indent = 0
    values: dict[str, str] = {}

    def close() -> None:
        if name is not None:
            tables.append(
                NeighborTable(
                    name=name,
                    rib_state=values.get("RIB State"),
                    send_state=values.get("Send state"),
                    active=_int(values.get("Active prefixes")),
                    received=_int(values.get("Received prefixes")),
                    accepted=_int(values.get("Accepted prefixes")),
                    suppressed=_int(values.get("Suppressed due to damping")),
                    advertised=_int(values.get("Advertised prefixes")),
                )
            )

    for line in lines:
        start = _TABLE_RE.match(line)
        if start is not None:
            close()
            indent, name, values = len(start.group(1)), start.group(2), {}
            continue
        if name is None:
            continue
        field = _TABLE_FIELD_RE.match(line)
        if field is not None:
            values.setdefault(field.group(1), field.group(2))
        elif len(line) - len(line.lstrip()) <= indent:
            close()  # Back at the neighbor's own indentation.
            name = None
    close()
    return tuple(tables)


def _parse_neighbor(lines: Sequence[str]) -> BgpNeighbor:
    """Build a neighbor from its block; ``lines[0]`` is the ``Peer:`` line."""
    header = _PEER_RE.match(lines[0])
    assert header is not None
    peer, peer_as, local, local_as = header.groups()
    address, _, port = peer.partition("+")
    local_address = (local or "").partition("+")[0]
    body = lines[1:]

    (description,) = _find(body, _DESCRIPTION_RE)
    group, routing_instance = _find(body, _GROUP_RE)
    peer_type, state = _find(body, _TYPE_RE)
    last_state, last_event = _find(body, _LAST_STATE_RE)
    (last_error,) = _find(body, _LAST_ERROR_RE)
    peer_id, local_id = _find(body, _PEER_ID_RE)

    errors = []
    for line in body:
        match = _ERROR_RE.match(line)
        if match is not None:
            errors.append(
                ErrorCount(match.group(1), int(match.group(2)), int(match.group(3)))
            )

    return BgpNeighbor(
        address=address,
        port=_int(port),
        peer_as=_int(peer_as),
        local_address=local_address if is_ip_address(local_address) else None,
        local_as=_int(local_as),
        description=description or None,
        group=group,
        routing_instance=routing_instance,
        peer_type=peer_type,
        state=state,
        last_state=last_state,
        last_event=last_event,
        last_error=None if last_error in (None, "", "None") else last_error,
        flaps=_int(_find(body, _FLAPS_RE)[0]),
        last_flap_event=_find(body, _LAST_FLAP_EVENT_RE)[0],
        errors=tuple(errors),
        hold_time=_seconds(_find(body, _HOLD_TIME_RE)[0]),
        active_hold_time=_seconds(_find(body, _ACTIVE_HOLD_TIME_RE)[0]),
        keepalive_interval=_seconds(_find(body, _KEEPALIVE_RE)[0]),
        peer_id=peer_id,
        local_id=local_id,
        tables=_parse_tables(body),
    )


def _text(value: object) -> str:
    return "-" if value is None else str(value)


def _render_neighbor(neighbor: BgpNeighbor) -> str:
    rows = [
        ("Description", _text(neighbor.description)),
        ("Group", _text(neighbor.group)),
        ("Type", _text(neighbor.peer_type)),
        ("Peer AS", _text(neighbor.peer_as)),
        ("Local AS", _text(neighbor.local_as)),
        ("State", _text(neighbor.state)),
        ("Last state", _text(neighbor.last_state)),
        ("Last error", _text(neighbor.last_error)),
        ("Flaps", _text(neighbor.flaps)),
        ("Last flap event", _text(neighbor.last_flap_event)),
        (
            "Notifications",
            "; ".join(
                f"{e.error} (sent {e.sent}, received {e.received})"
                for e in neighbor.errors
            )
            or "-",
        ),
        (
            "Hold time",
            "-" if neighbor.hold_time is None else f"{neighbor.hold_time}s",
        ),
    ]
    width = max(len(label) for label, _ in rows) + 1
    lines = [f"Peer {neighbor.address}"]
    lines += [f"  {label + ':':<{width}}  {value}" for label, value in rows]
    if neighbor.tables:
        table = format_table(
            ["TABLE", "ACTIVE", "RECEIVED", "ACCEPTED", "ADVERTISED"],
            [
                [
                    t.name,
                    _text(t.active),
                    _text(t.received),
                    _text(t.accepted),
                    _text(t.advertised),
                ]
                for t in neighbor.tables
            ],
        )
        lines.append("")
        lines += [f"  {line}" for line in table.splitlines()]
    return "\n".join(lines)


def render_bgp_neighbors(report: BgpNeighborReport) -> str:
    """Return one plain-text block per neighbor."""
    return "\n\n".join(_render_neighbor(n) for n in report.neighbors)


@register(name="bgp-neighbor", command="show bgp neighbor", render=render_bgp_neighbors)
def parse_bgp_neighbor(text: str) -> BgpNeighborReport:
    """Parse Junos ``show bgp neighbor`` output for one or more neighbors.

    Raises ParseError if the text holds no neighbor at all. Inside a
    neighbor, missing or unknown lines never raise.
    """
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if _peer_address(line) is not None:
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)

    if not blocks:
        if BGP_NOT_RUNNING in text:
            raise ParseError("BGP is not running on this device")
        raise ParseError(
            "not 'show bgp neighbor' output: no 'Peer: <address> AS ...' line found"
        )
    return BgpNeighborReport(tuple(_parse_neighbor(block) for block in blocks))
