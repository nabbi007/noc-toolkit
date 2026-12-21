"""Triage: rank what is wrong in parsed router output, worst first.

``noctk triage bgp FILE`` takes ``show bgp summary`` or ``show bgp neighbor``
output, tells which one it is from a marker line, runs that one parser and
ranks the problem peers:

1. **down**: any state but Established. Most recently down first, when the
   output says how long (summary only); otherwise in file order.
2. **flapping**: Established with at least FLAP_COUNT flaps. The summary
   also says how long the session has been up; a peer up for RECENT_SECONDS
   or more is not counted, because the flap counter covers the peer's whole
   life. Most flaps first.
3. **no-accepted-prefixes**: Established with 0 prefixes accepted across
   all its tables. A peer whose output lists no table is not counted: the
   count is unknown, not zero. File order.

A peer is listed once, under its worst problem.
"""

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from noctk.junos import BGP_NOT_RUNNING
from noctk.parsers.bgp_neighbor import (
    BgpNeighbor,
    looks_like_bgp_neighbor,
    parse_bgp_neighbor,
)
from noctk.parsers.bgp_summary import (
    ESTABLISHED,
    BgpPeer,
    looks_like_bgp_summary,
    parse_bgp_summary,
)
from noctk.registry import ParseError
from noctk.render import format_table

FLAP_COUNT = 3
RECENT_SECONDS = 86400

SUMMARY = "show bgp summary"
NEIGHBOR = "show bgp neighbor"

DOWN = "down"
FLAPPING = "flapping"
NO_ACCEPTED = "no-accepted-prefixes"
_TIERS = (DOWN, FLAPPING, NO_ACCEPTED)


@dataclass(frozen=True, slots=True)
class PeerProblem:
    rank: int
    """1 is the worst."""
    address: str
    asn: int | None
    description: str | None
    """From ``show bgp neighbor``; the summary has none."""
    problem: str
    """``down``, ``flapping`` or ``no-accepted-prefixes``."""
    state: str | None
    last_up_down: str | None
    """How long the peer has been in its state, as Junos printed it
    (``3:41:07``, ``2w1d 11:40:02``). From ``show bgp summary``; None for
    ``show bgp neighbor``, which does not print it."""
    flaps: int | None
    last_error: str | None
    """From ``show bgp neighbor``; None if it said ``None``."""
    reason: str
    """One short sentence for a ticket or chat."""


@dataclass(frozen=True, slots=True)
class BgpTriage:
    command: str
    """``show bgp summary`` or ``show bgp neighbor``: what the file held."""
    peer_count: int
    """Peers in the output, problem or not."""
    problems: tuple[PeerProblem, ...]
    """Worst first."""


@dataclass(frozen=True, slots=True)
class _Found:
    """A problem before ranking: tier, then sort key, then file order."""

    tier: int
    key: int
    index: int
    problem: PeerProblem


def rules_text(command: str) -> str:
    """The rules applied to ``command`` output, as one line of text."""
    flapping = f"{FLAP_COUNT} or more flaps"
    if command == SUMMARY:
        flapping += f" and up less than {RECENT_SECONDS // 3600}h"
    else:
        flapping += " (this output has no up time to check)"
    return (
        "down = any state but Established; "
        f"flapping = {flapping}; "
        "no accepted prefixes = Established with 0 accepted across all tables"
    )


def _flaps(count: int | None) -> str:
    if not count:
        return ""
    return f", {count} flap" if count == 1 else f", {count} flaps"


def _prefixes_reason(received: int | None) -> str:
    if received:
        return f"Established but 0 of {received} received prefixes accepted"
    return "Established but no prefixes received"


def _found(
    tier: str, key: int, index: int, peer: dict[str, Any], reason: str
) -> _Found:
    return _Found(
        tier=_TIERS.index(tier),
        key=key,
        index=index,
        problem=PeerProblem(rank=0, problem=tier, reason=reason, **peer),
    )


def _summary_problem(index: int, peer: BgpPeer) -> _Found | None:
    common: dict[str, Any] = {
        "address": peer.address,
        "asn": peer.asn,
        "description": None,
        "state": peer.state,
        "last_up_down": peer.last_up_down,
        "flaps": peer.flaps,
        "last_error": None,
    }
    seconds = peer.last_up_down_seconds
    if not peer.established:
        # The time is quoted as Junos printed it: ``3:41:07``, ``2w1d 11:40:02``.
        since = f" for {peer.last_up_down}"
        # Most recently down first; unknown durations go last.
        key = seconds if seconds is not None else 1 << 62
        reason = f"{peer.state}{since}{_flaps(peer.flaps)}"
        return _found(DOWN, key, index, common, reason)
    recent = seconds is None or seconds < RECENT_SECONDS
    if peer.flaps >= FLAP_COUNT and recent:
        reason = f"{peer.flaps} flaps, up {peer.last_up_down}"
        return _found(FLAPPING, -peer.flaps, index, common, reason)
    if peer.routes and peer.accepted == 0:
        reason = _prefixes_reason(peer.received)
        return _found(NO_ACCEPTED, 0, index, common, reason)
    return None


def _neighbor_problem(index: int, peer: BgpNeighbor) -> _Found | None:
    common: dict[str, Any] = {
        "address": peer.address,
        "asn": peer.peer_as,
        "description": peer.description,
        "state": peer.state,
        "last_up_down": None,
        "flaps": peer.flaps,
        "last_error": peer.last_error,
    }
    error = "" if peer.last_error is None else f", last error {peer.last_error}"
    if peer.state is not None and peer.state != ESTABLISHED:
        reason = f"{peer.state}{error}{_flaps(peer.flaps)}"
        return _found(DOWN, 0, index, common, reason)
    if peer.state is None:
        return None  # No State line: cannot tell up from down.
    if peer.flaps is not None and peer.flaps >= FLAP_COUNT:
        reason = f"{peer.flaps} flaps{error}"
        return _found(FLAPPING, -peer.flaps, index, common, reason)
    accepted = [t.accepted for t in peer.tables if t.accepted is not None]
    if accepted and sum(accepted) == 0:
        received = [t.received for t in peer.tables if t.received is not None]
        reason = _prefixes_reason(sum(received) if received else None)
        return _found(NO_ACCEPTED, 0, index, common, reason)
    return None


def _rank(found: Sequence[_Found | None]) -> tuple[PeerProblem, ...]:
    ordered = sorted(
        (f for f in found if f is not None),
        key=lambda f: (f.tier, f.key, f.index),
    )
    return tuple(
        dataclasses.replace(f.problem, rank=rank)
        for rank, f in enumerate(ordered, start=1)
    )


def triage_bgp(text: str) -> BgpTriage:
    """Rank the problem peers in ``show bgp summary`` or ``show bgp neighbor``.

    Runs only the parser for the output the text holds. Raises ParseError
    if the text holds neither, both, or output its parser rejects.
    """
    summary = looks_like_bgp_summary(text)
    neighbor = looks_like_bgp_neighbor(text)
    if summary and neighbor:
        raise ParseError(
            f"holds both '{SUMMARY}' and '{NEIGHBOR}' output; triage one at a time"
        )
    if summary:
        peers = parse_bgp_summary(text).peers
        return BgpTriage(
            command=SUMMARY,
            peer_count=len(peers),
            problems=_rank([_summary_problem(i, p) for i, p in enumerate(peers)]),
        )
    if neighbor:
        neighbors = parse_bgp_neighbor(text).neighbors
        return BgpTriage(
            command=NEIGHBOR,
            peer_count=len(neighbors),
            problems=_rank([_neighbor_problem(i, n) for i, n in enumerate(neighbors)]),
        )
    if BGP_NOT_RUNNING in text:
        raise ParseError("BGP is not running on this device")
    raise ParseError(
        f"not '{SUMMARY}' or '{NEIGHBOR}' output: no 'Groups: ... Peers: ...' "
        "line or 'Peer: <address> AS ...' line found"
    )


# --- text output ------------------------------------------------------------


def _peers(n: int) -> str:
    return f"{n} peer" if n == 1 else f"{n} peers"


def render_bgp_triage(result: BgpTriage) -> str:
    """One heading line, then one row per problem peer; one line if none."""
    if result.peer_count == 0:
        return f"{result.command}: no peers in the output."
    if not result.problems:
        everyone = (
            "the only peer is"
            if result.peer_count == 1
            else (f"all {result.peer_count} peers are")
        )
        return (
            f"{result.command}: {everyone} healthy. "
            f"Rules: {rules_text(result.command)}."
        )
    count = len(result.problems)
    noun = "problem peer" if count == 1 else "problem peers"
    heading = f"{result.command}: {count} {noun} of {result.peer_count}, worst first"
    show_description = any(p.description for p in result.problems)
    headers = ["#", "PEER", "AS"]
    headers += ["DESCRIPTION"] if show_description else []
    headers += ["PROBLEM", "REASON"]
    rows = []
    for p in result.problems:
        row = [str(p.rank), p.address, "-" if p.asn is None else str(p.asn)]
        row += [p.description or "-"] if show_description else []
        row += [p.problem, p.reason]
        rows.append(row)
    table = format_table(headers, rows)
    return "\n".join([heading, *(f"  {line}" for line in table.splitlines())])


@dataclass(frozen=True, slots=True)
class Triage:
    run: Callable[[str], Any]
    """Raw command output in, result dataclass out; raises ParseError."""
    render: Callable[[Any], str]


TRIAGES: dict[str, Triage] = {
    "bgp": Triage(run=triage_bgp, render=render_bgp_triage),
}
"""What ``noctk triage`` offers, by name."""
