"""Parser for Junos ``show isis adjacency``, plain or ``detail``.

The plain form is one row per adjacency::

    Interface             System         L State        Hold (secs) SNPA
    ae0.0                 core2-ams      2  Up                   24

The ``detail`` form is a block per adjacency: the system name on its own
line, then indented ``Key: value`` lines. Only the lines holding the fields
of the plain form are read; the rest of a block is skipped.
"""

import re
from dataclasses import dataclass

from noctk.junos import PROMPT_RE
from noctk.registry import Filter, ParseError, register
from noctk.render import format_table

ISIS_NOT_RUNNING = "IS-IS instance is not running"

_HEADER_RE = re.compile(r"^Interface\s+System\s+L\s+State\b")
_ROW_RE = re.compile(
    r"^(?P<interface>\S+)\s+(?P<system>\S+)\s+(?P<level>[123])\s+(?P<state>\S+)"
    r"\s+(?P<hold>\d+)(?:\s+(?P<snpa>\S+))?\s*$"
)
_MORE_RE = re.compile(r"^---\(more")

_DETAIL_START_RE = re.compile(r"^\s+Interface:\s.*\bLevel:")
_DETAIL_RE = re.compile(
    r"^\s+Interface: (?P<interface>\S+), Level: (?P<level>[123]), "
    r"State: (?P<state>[^,]+), Expires in (?P<hold>\d+) secs\s*$"
)
_MAC_RE = re.compile(r"\bMAC address: (\S+?),?(\s|$)")


@dataclass(frozen=True, slots=True)
class Adjacency:
    interface: str
    system: str
    """Neighbor's hostname, or its system ID if Junos could not resolve it."""
    level: int
    """1, 2, or 3 for a point-to-point adjacency at both levels."""
    state: str
    """As Junos prints it: ``Up``, ``Down``, ``Initializing``, ``New``..."""
    hold: int
    """Seconds until the adjacency expires."""
    snpa: str | None = None
    """Neighbor's MAC address; None on point-to-point interfaces."""

    @property
    def is_up(self) -> bool:
        return self.state == "Up"


@dataclass(frozen=True, slots=True)
class IsisAdjacencies:
    adjacencies: tuple[Adjacency, ...]
    down_only: bool = False
    """True when only_down() has removed the adjacencies that are Up."""


def only_down(report: IsisAdjacencies) -> IsisAdjacencies:
    """Keep only the adjacencies whose state is not ``Up``."""
    kept = tuple(adj for adj in report.adjacencies if not adj.is_up)
    return IsisAdjacencies(adjacencies=kept, down_only=True)


def render_isis_adjacency(report: IsisAdjacencies) -> str:
    """Return a one-line count followed by the adjacency table."""
    total = len(report.adjacencies)
    if report.down_only:
        if not total:
            return "No adjacency is in a state other than Up."
        count = f"Adjacencies not Up: {total}"
    else:
        up = sum(adj.is_up for adj in report.adjacencies)
        count = f"Adjacencies: {total}  up: {up}  not up: {total - up}"
    rows = [
        [
            adj.interface,
            adj.system,
            str(adj.level),
            adj.state,
            str(adj.hold),
            adj.snpa or "",
        ]
        for adj in report.adjacencies
    ]
    table = format_table(
        ["INTERFACE", "SYSTEM", "LEVEL", "STATE", "HOLD", "SNPA"], rows
    )
    return f"{count}\n\n{table}"


def _skip(line: str) -> bool:
    return not line.strip() or bool(PROMPT_RE.match(line) or _MORE_RE.match(line))


def _parse_brief(lines: list[str]) -> list[Adjacency]:
    start = next(
        i
        for i, line in enumerate(lines)
        if _HEADER_RE.match(line) or _ROW_RE.match(line)
    )
    adjacencies = []
    for lineno, line in enumerate(lines[start:], start=start + 1):
        if _skip(line) or _HEADER_RE.match(line):
            continue
        match = _ROW_RE.match(line)
        if match is None:
            raise ParseError(f"line {lineno}: cannot read {line.strip()!r}")
        adjacencies.append(
            Adjacency(
                interface=match["interface"],
                system=match["system"],
                level=int(match["level"]),
                state=match["state"],
                hold=int(match["hold"]),
                snpa=match["snpa"],
            )
        )
    return adjacencies


def _parse_detail(lines: list[str]) -> list[Adjacency]:
    adjacencies: list[Adjacency] = []
    # The block being read: its system name and the line that was on, then
    # the fields found so far (None until the 'Interface:' line is seen).
    system: tuple[int, str] | None = None
    fields: re.Match[str] | None = None
    snpa: str | None = None

    def close() -> None:
        if system is None:
            return
        if fields is not None:
            adjacencies.append(
                Adjacency(
                    interface=fields["interface"],
                    system=system[1],
                    level=int(fields["level"]),
                    state=fields["state"].strip(),
                    hold=int(fields["hold"]),
                    snpa=snpa,
                )
            )
        elif adjacencies:
            # Before the first adjacency this is a banner line, not a block.
            raise ParseError(
                f"line {system[0]}: no 'Interface:' line for adjacency {system[1]!r}"
            )

    for lineno, line in enumerate(lines, start=1):
        if _skip(line):
            continue
        if not line[0].isspace():
            close()
            system, fields, snpa = (lineno, line.strip()), None, None
            continue
        if line.lstrip().startswith("Interface:"):
            match = _DETAIL_RE.match(line)
            if match is None or system is None or fields is not None:
                raise ParseError(f"line {lineno}: cannot read {line.strip()!r}")
            fields = match
        elif mac := _MAC_RE.search(line):
            snpa = mac[1]
    close()
    return adjacencies


@register(
    name="isis-adjacency",
    command="show isis adjacency",
    render=render_isis_adjacency,
    filters={
        "down": Filter(
            help="show only the adjacencies that are not Up",
            apply=only_down,
        )
    },
)
def parse_isis_adjacency(text: str) -> IsisAdjacencies:
    """Parse Junos ``show isis adjacency`` or ``show isis adjacency detail``.

    In the plain form the column header is optional, so output cut down with
    ``| match`` still parses. Raises ParseError if the text holds no
    adjacencies, or a line among them cannot be read.
    """
    lines = text.splitlines()
    if any(_DETAIL_START_RE.match(line) for line in lines):
        adjacencies = _parse_detail(lines)
    elif any(_HEADER_RE.match(line) or _ROW_RE.match(line) for line in lines):
        adjacencies = _parse_brief(lines)
    elif ISIS_NOT_RUNNING in text:
        raise ParseError("IS-IS is not running on this device")
    else:
        raise ParseError(
            "not 'show isis adjacency' output: no 'Interface  System  L  State' "
            "header, adjacency rows or 'Interface: ..., Level: ...' lines found"
        )
    return IsisAdjacencies(adjacencies=tuple(adjacencies))
