"""Provider incident email: a subject and a short body from BGP output.

``noctk email provider FILE --circuit ID --route ROUTE --date DD/MM/YYYY``
runs the BGP triage (see noctk.triage), words it with the ticket code (see
noctk.tickets) and prints:

    Subject: Incident Report - <Circuit ID> (<route>) Link Issue - <date>

    Hello [Recipient],

    Circuit ID: <Circuit ID>
    Issue: <short issue>

    <one or two plain sentences from the ticket text>

    Regards,
    Illiasu Abubakar, NOC Engineer, WACREN

Like the ticket, it states what the output shows and never says why, and
it asks the provider for nothing beyond the email itself.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from noctk.registry import ParseError
from noctk.tickets import HEALTHY, NO_PEERS, bgp_sentences
from noctk.triage import DOWN, FLAPPING, NO_ACCEPTED, BgpTriage, triage_bgp

GREETING = "Hello [Recipient],"
SIGNATURE = "Illiasu Abubakar, NOC Engineer, WACREN"
MAX_SENTENCES = 2
DATE_FORMAT = "%d/%m/%Y"
_DATE_SHAPE = re.compile(r"\d{2}/\d{2}/\d{4}")

_ISSUE_WORDS = {
    DOWN: "down",
    FLAPPING: "flapping",
    NO_ACCEPTED: "up with 0 accepted prefixes",
}


@dataclass(frozen=True, slots=True)
class Circuit:
    """What the email is about: given on the command line, not parsed."""

    circuit_id: str
    route: str
    """Route and capacity, such as ``Lagos-Accra 10G``."""
    date: str
    """DD/MM/YYYY, as given."""


def check_date(value: str) -> str:
    """Return ``value`` if it is a real DD/MM/YYYY date; raise ValueError if not.

    Day and month need two digits each, so ``1/2/2026`` is refused as well
    as ``31/02/2026``.
    """
    if not _DATE_SHAPE.fullmatch(value):
        raise ValueError(f"{value!r} is not a DD/MM/YYYY date")
    try:
        datetime.strptime(value, DATE_FORMAT)
    except ValueError:
        raise ValueError(f"{value!r} is not a real date") from None
    return value


def check_field(value: str, name: str) -> str:
    """Return ``value`` stripped; raise ValueError if empty or multi-line.

    A line break would split the subject line.
    """
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{name} must not be empty")
    if "\n" in stripped or "\r" in stripped:
        raise ValueError(f"{name} must be on one line")
    return stripped


def subject(circuit: Circuit) -> str:
    return (
        f"Incident Report - {circuit.circuit_id} ({circuit.route}) "
        f"Link Issue - {circuit.date}"
    )


def issue(result: BgpTriage) -> str:
    """``BGP session down``, or ``2 BGP sessions: down, flapping``."""
    kinds = list(dict.fromkeys(p.problem for p in result.problems))
    words = ", ".join(_ISSUE_WORDS[k] for k in kinds)
    count = len(result.problems)
    if count == 1:
        return f"BGP session {words}"
    return f"{count} BGP sessions: {words}"


def provider_email(result: BgpTriage, circuit: Circuit) -> str:
    """The whole email, subject line first.

    Raises ParseError if the triage found nothing to report.
    """
    if not result.problems:
        message = HEALTHY if result.peer_count else NO_PEERS
        raise ParseError(message.replace("no ticket", "no email"))
    lines = [
        f"Subject: {subject(circuit)}",
        "",
        GREETING,
        "",
        f"Circuit ID: {circuit.circuit_id}",
        f"Issue: {issue(result)}",
        "",
        " ".join(bgp_sentences(result, MAX_SENTENCES)),
        "",
        "Regards,",
        SIGNATURE,
    ]
    return "\n".join(lines)


def email_provider(text: str, circuit: Circuit) -> str:
    """Triage ``show bgp summary`` or ``show bgp neighbor`` output and email it.

    Raises ParseError if the text is neither or holds no problem.
    """
    return provider_email(triage_bgp(text), circuit)


EMAILS: dict[str, Callable[[str, Circuit], str]] = {"provider": email_provider}
"""Email name to function: raw command output and circuit in, email out."""
