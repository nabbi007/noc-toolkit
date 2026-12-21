"""Parser for Junos ``show bgp summary``."""

import logging
import re
from dataclasses import dataclass

from noctk.junos import (
    BGP_NOT_RUNNING,
    PROMPT_RE,
    is_ip_address,
    parse_duration,
)
from noctk.registry import ParseError, register
from noctk.render import format_table

log = logging.getLogger(__name__)

ESTABLISHED = "Established"

_GROUPS_RE = re.compile(r"^Groups:\s*(\d+)\s+Peers:\s*(\d+)\s+Down peers:\s*(\d+)")
_COUNTS_RE = re.compile(r"^(\d+)/(\d+)/(\d+)/(\d+)$")
_RIB_LINE_RE = re.compile(r"^\s+(\S+):\s+(\d+)/(\d+)/(\d+)/(\d+)\s*$")


@dataclass(frozen=True, slots=True)
class RibTotals:
    """One row of the routing-table totals at the top of the output."""

    name: str
    total_paths: int
    active_paths: int
    suppressed: int
    history: int
    damp_state: int
    pending: int


@dataclass(frozen=True, slots=True)
class PeerRoutes:
    """Prefix counts for one peer in one routing table.

    ``table`` is None when Junos prints the counts on the peer line itself
    without naming the table.
    """

    table: str | None
    active: int
    received: int
    accepted: int
    damped: int


@dataclass(frozen=True, slots=True)
class BgpPeer:
    address: str
    asn: int
    in_packets: int
    out_packets: int
    out_queue: int
    flaps: int
    last_up_down: str
    """Time in the current state, as Junos printed it (e.g. ``6w3d 4:12:55``)."""
    last_up_down_seconds: int | None
    """The same time in seconds, or None if the text was not understood."""
    state: str
    routes: tuple[PeerRoutes, ...]
    """Per-table prefix counts. Empty unless the peer is Established."""

    @property
    def established(self) -> bool:
        return self.state == ESTABLISHED

    @property
    def received(self) -> int | None:
        """Prefixes received across all tables, or None if not Established."""
        return sum(r.received for r in self.routes) if self.established else None

    @property
    def accepted(self) -> int | None:
        """Prefixes accepted across all tables, or None if not Established."""
        return sum(r.accepted for r in self.routes) if self.established else None


@dataclass(frozen=True, slots=True)
class BgpSummary:
    groups: int
    peer_count: int
    """The ``Peers:`` total from the header line."""
    down_peers: int
    tables: tuple[RibTotals, ...]
    peers: tuple[BgpPeer, ...]


def _routes(table: str | None, counts: tuple[str, ...]) -> PeerRoutes:
    active, received, accepted, damped = (int(c) for c in counts)
    return PeerRoutes(table, active, received, accepted, damped)


def _parse_peer(address: str, fields: list[str], lineno: int) -> BgpPeer:
    """Build a peer from the columns that follow the address."""
    bad = ParseError(f"line {lineno}: cannot read the peer line for {address}")
    if len(fields) < 7 or not all(f.isdigit() for f in fields[:5]):
        raise bad
    asn, in_packets, out_packets, out_queue, flaps = (int(f) for f in fields[:5])

    # Last Up/Dwn is one or two tokens that start with a digit; the state
    # that follows is either a word or Active/Received/Accepted/Damped counts.
    rest = fields[5:]
    state_at = next(
        (
            i
            for i, token in enumerate(rest)
            if not token[0].isdigit() or _COUNTS_RE.match(token)
        ),
        None,
    )
    if state_at is None or state_at == 0 or state_at > 2:
        raise bad
    last_up_down = " ".join(rest[:state_at])
    state = rest[state_at]

    routes: list[PeerRoutes] = []
    if _COUNTS_RE.match(state):
        for token in rest[state_at:]:
            match = _COUNTS_RE.match(token)
            if match is None:
                raise bad
            routes.append(_routes(None, match.groups()))
        state = ESTABLISHED
    elif state == "Establ":
        state = ESTABLISHED

    return BgpPeer(
        address=address,
        asn=asn,
        in_packets=in_packets,
        out_packets=out_packets,
        out_queue=out_queue,
        flaps=flaps,
        last_up_down=last_up_down,
        last_up_down_seconds=parse_duration(last_up_down),
        state=state,
        routes=tuple(routes),
    )


def _with_routes(peer: BgpPeer, extra: PeerRoutes) -> BgpPeer:
    return BgpPeer(
        **{name: getattr(peer, name) for name in BgpPeer.__slots__ if name != "routes"},
        routes=(*peer.routes, extra),
    )


def looks_like_bgp_summary(text: str) -> bool:
    """True if ``text`` has the ``Groups: ... Peers: ... Down peers:`` line.

    A cheap check for telling outputs apart; it does not parse.
    """
    return any(_GROUPS_RE.match(line.strip()) for line in text.splitlines())


def render_bgp_summary(summary: BgpSummary) -> str:
    """Return the summary as plain-text tables."""
    blocks = [
        f"Groups: {summary.groups}  Peers: {summary.peer_count}  "
        f"Down peers: {summary.down_peers}"
    ]
    if summary.tables:
        blocks.append(
            format_table(
                ["TABLE", "TOTAL PATHS", "ACTIVE PATHS"],
                [
                    [t.name, str(t.total_paths), str(t.active_paths)]
                    for t in summary.tables
                ],
            )
        )
    blocks.append(
        format_table(
            ["PEER", "AS", "STATE", "FLAPS", "LAST UP/DOWN", "RECEIVED", "ACCEPTED"],
            [
                [
                    p.address,
                    str(p.asn),
                    p.state,
                    str(p.flaps),
                    p.last_up_down,
                    "-" if p.received is None else str(p.received),
                    "-" if p.accepted is None else str(p.accepted),
                ]
                for p in summary.peers
            ],
        )
    )
    return "\n\n".join(blocks)


@register(name="bgp-summary", command="show bgp summary", render=render_bgp_summary)
def parse_bgp_summary(text: str) -> BgpSummary:
    """Parse Junos ``show bgp summary`` output.

    Raises ParseError if the text is not BGP summary output or a line in the
    table or peer sections cannot be read.
    """
    lines = text.splitlines()

    header_at = None
    for i, line in enumerate(lines):
        match = _GROUPS_RE.match(line.strip())
        if match is not None:
            header_at = i
            groups, peer_count, down_peers = (int(g) for g in match.groups())
            break
    if header_at is None:
        if BGP_NOT_RUNNING in text:
            raise ParseError("BGP is not running on this device")
        raise ParseError(
            "not 'show bgp summary' output: "
            "no 'Groups: ... Peers: ... Down peers: ...' line found"
        )

    tables: list[RibTotals] = []
    peers: list[BgpPeer] = []
    pending_table: str | None = None
    pending_address: str | None = None
    in_peers = False

    for lineno, line in enumerate(lines[header_at + 1 :], start=header_at + 2):
        tokens = line.split()
        if not tokens or PROMPT_RE.match(line):
            continue

        if not in_peers:
            if tokens[0] == "Peer" and "AS" in tokens:
                in_peers = True
            elif tokens[0] == "Table" or line.startswith("Unconfigured peers:"):
                continue
            elif len(tokens) == 1 and pending_table is None:
                pending_table = tokens[0]
            elif all(t.isdigit() for t in tokens[-6:]) and (
                (len(tokens) == 7 and pending_table is None)
                or (len(tokens) == 6 and pending_table is not None)
            ):
                name = pending_table if pending_table is not None else tokens[0]
                tables.append(RibTotals(name, *(int(t) for t in tokens[-6:])))
                pending_table = None
            else:
                raise ParseError(
                    f"line {lineno}: unexpected line in the table totals: "
                    f"{line.strip()!r}"
                )
            continue

        if line[0].isspace():
            rib = _RIB_LINE_RE.match(line)
            if pending_address is not None:
                peers.append(_parse_peer(pending_address, tokens, lineno))
                pending_address = None
            elif rib is not None and peers:
                table, *counts = rib.groups()
                peers[-1] = _with_routes(peers[-1], _routes(table, tuple(counts)))
            else:
                raise ParseError(
                    f"line {lineno}: unexpected line in the peer list: {line.strip()!r}"
                )
        elif pending_address is None and is_ip_address(tokens[0]):
            if len(tokens) == 1:
                pending_address = tokens[0]  # Long address; columns follow.
            else:
                peers.append(_parse_peer(tokens[0], tokens[1:], lineno))
        else:
            raise ParseError(
                f"line {lineno}: unexpected line in the peer list: {line.strip()!r}"
            )

    if not in_peers:
        raise ParseError(
            "not 'show bgp summary' output: no 'Peer  AS  InPkt ...' header found"
        )
    if pending_address is not None:
        raise ParseError(f"output ends after the address {pending_address}")
    if len(peers) != peer_count:
        log.warning(
            "header says %d peers but %d were listed; the output may be cut off",
            peer_count,
            len(peers),
        )

    return BgpSummary(
        groups=groups,
        peer_count=peer_count,
        down_peers=down_peers,
        tables=tuple(tables),
        peers=tuple(peers),
    )
