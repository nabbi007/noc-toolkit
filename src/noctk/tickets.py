"""Ticket text: a few plain sentences built from a triage result.

``noctk ticket bgp FILE`` runs the BGP triage (see noctk.triage) and words
its ranked problem peers as 2 to 4 sentences to paste into a ticket. It
states what the output shows: peer, AS, state, how long, flaps and the last
error when known. It never says why.

- One problem peer: one sentence for the peer, its state and how long, then
  one for its flaps and last error.
- Two to four: one sentence per peer, worst first.
- More than four: the three worst get a sentence each, and a fourth names
  the rest.
"""

from collections.abc import Callable

from noctk.triage import DOWN, FLAPPING, BgpTriage, PeerProblem, triage_bgp

HEALTHY = "No BGP problems found, no ticket needed."
NO_PEERS = "No BGP peers in the output, no ticket needed."
MAX_SENTENCES = 4


def _who(problem: PeerProblem) -> str:
    """``BGP peer 192.0.2.21 (AS 64521, TRANSIT-B backup link)``."""
    details = [] if problem.asn is None else [f"AS {problem.asn}"]
    if problem.description:
        details.append(problem.description)
    inside = f" ({', '.join(details)})" if details else ""
    return f"BGP peer {problem.address}{inside}"


def _state(problem: PeerProblem) -> str:
    """The peer's state and how long, as a verb phrase."""
    since = problem.last_up_down
    if problem.problem == DOWN:
        if problem.state is None:
            return "is not Established"
        if since is None:
            return f"is in state {problem.state}"
        return f"has been in state {problem.state} for {since}"
    up = "is Established" if since is None else f"has been Established for {since}"
    if problem.problem == FLAPPING:
        return up
    return f"{up} but has 0 accepted prefixes"


def _flapped(flaps: int) -> str:
    if flaps == 0:
        return "has not flapped"
    return "has flapped once" if flaps == 1 else f"has flapped {flaps} times"


def _details_sentence(problem: PeerProblem) -> str:
    """The second sentence for a single peer: flaps and last error."""
    error = problem.last_error
    if problem.flaps is not None:
        sentence = f"It {_flapped(problem.flaps)}"
        if error is not None:
            sentence += f" and the last error was {error}"
        return sentence + "."
    if error is not None:
        return f"The last error was {error}."
    return "The output shows no flap count or last error."


def _peer_sentence(problem: PeerProblem) -> str:
    """Everything about one peer in a single sentence."""
    sentence = f"{_who(problem)} {_state(problem)}"
    if problem.flaps is not None:
        sentence += f" and {_flapped(problem.flaps)}"
    if problem.last_error is not None:
        sentence += f", last error {problem.last_error}"
    return sentence + "."


def _short(problem: PeerProblem) -> str:
    """``192.0.2.4 (AS 65004, Active)`` for the closing list."""
    if problem.problem == DOWN:
        what = problem.state or "down"
    elif problem.problem == FLAPPING:
        what = "Established" if problem.flaps is None else f"{problem.flaps} flaps"
    else:
        what = "0 accepted prefixes"
    asn = "" if problem.asn is None else f"AS {problem.asn}, "
    return f"{problem.address} ({asn}{what})"


def bgp_sentences(result: BgpTriage, limit: int = MAX_SENTENCES) -> list[str]:
    """The plain sentences for a triage with problems, at most ``limit`` (2+).

    One peer gives two sentences. Up to ``limit`` peers give one each, worst
    first. More than that: the ``limit - 1`` worst get one each, and a last
    sentence names the rest. Returns no sentences if there are no problems.
    """
    if limit < 2:
        raise ValueError(f"limit must be at least 2, got {limit}")
    problems = result.problems
    if not problems:
        return []
    if len(problems) == 1:
        (only,) = problems
        return [f"{_who(only)} {_state(only)}.", _details_sentence(only)]
    if len(problems) <= limit:
        return [_peer_sentence(p) for p in problems]
    shown = limit - 1
    rest = problems[shown:]
    closing = (
        f"{len(rest)} more peers also have problems: "
        f"{', '.join(_short(p) for p in rest)}."
    )
    return [*(_peer_sentence(p) for p in problems[:shown]), closing]


def bgp_ticket(result: BgpTriage) -> str:
    """Word a BGP triage result as 2 to 4 plain sentences on one line."""
    if not result.problems:
        return HEALTHY if result.peer_count else NO_PEERS
    return " ".join(bgp_sentences(result, MAX_SENTENCES))


def ticket_bgp(text: str) -> str:
    """Triage ``show bgp summary`` or ``show bgp neighbor`` output and word it.

    Raises ParseError, from the triage, if the text is neither.
    """
    return bgp_ticket(triage_bgp(text))


TICKETS: dict[str, Callable[[str], str]] = {"bgp": ticket_bgp}
"""Ticket name to function: raw command output in, ticket text out."""
