"""Parser for Junos ``show interfaces terse``.

Each physical interface (``ge-0/0/0``) is followed by its logical units
(``ge-0/0/0.0``). A unit's first protocol family and address share its
line; further families and addresses follow on indented lines with the
other columns blank.
"""

import dataclasses
import re
from dataclasses import dataclass

from noctk.junos import PROMPT_RE
from noctk.registry import Filter, ParseError, register
from noctk.render import format_table

_HEADER_RE = re.compile(r"^Interface\s+Admin\s+Link\b")
_INTERFACE_RE = re.compile(r"^\S+\s+(up|down)\s+(up|down)(\s|$)")
_MORE_RE = re.compile(r"^---\(more")
_ARROW = "-->"


@dataclass(frozen=True, slots=True)
class Address:
    """One Local/Remote pair; either side may be missing."""

    local: str | None = None
    remote: str | None = None


@dataclass(frozen=True, slots=True)
class Family:
    """A protocol family on a logical unit, such as ``inet`` or ``aenet``."""

    name: str
    addresses: tuple[Address, ...] = ()


@dataclass(frozen=True, slots=True)
class LogicalUnit:
    name: str
    admin: str
    """``up`` or ``down``."""
    link: str
    """``up`` or ``down``."""
    families: tuple[Family, ...] = ()


@dataclass(frozen=True, slots=True)
class PhysicalInterface:
    name: str
    admin: str | None
    """``up`` or ``down``; None if the output had units but not this line."""
    link: str | None
    units: tuple[LogicalUnit, ...] = ()

    @property
    def is_down(self) -> bool:
        """Admin up but link down."""
        return self.admin == "up" and self.link == "down"

    @property
    def down_units(self) -> tuple[LogicalUnit, ...]:
        """Units that are admin up but link down.

        Empty when the physical interface is admin down: its units are down
        because the port is disabled, not because of a fault.
        """
        if self.admin == "down":
            return ()
        return tuple(u for u in self.units if u.admin == "up" and u.link == "down")


@dataclass(frozen=True, slots=True)
class InterfacesTerse:
    interfaces: tuple[PhysicalInterface, ...]
    down_only: bool = False
    """True when only_down() has removed everything that is not down."""


def only_down(report: InterfacesTerse) -> InterfacesTerse:
    """Keep only what is admin up with link down.

    A physical interface stays if it is down itself or has a down unit; of
    its units only the down ones stay.
    """
    kept = [
        dataclasses.replace(iface, units=iface.down_units)
        for iface in report.interfaces
        if iface.is_down or iface.down_units
    ]
    return InterfacesTerse(interfaces=tuple(kept), down_only=True)


def _is_address(token: str) -> bool:
    """Tell an address (or the ``-->`` arrow) from a protocol family name."""
    return token[0].isdigit() or any(char in token for char in ":./>")


def _family_and_address(
    tokens: list[str], lineno: int, line: str
) -> tuple[str | None, Address | None]:
    """Read ``[family] [local] [--> remote]`` from the end of a line."""
    bad = ParseError(f"line {lineno}: cannot read {line.strip()!r}")
    family = None
    if tokens and not _is_address(tokens[0]):
        family, tokens = tokens[0], tokens[1:]
    if not tokens:
        return family, None
    if _ARROW in tokens:
        at = tokens.index(_ARROW)
        local, remote = tokens[:at], tokens[at + 1 :]
        if len(local) > 1 or len(remote) != 1:
            raise bad
        return family, Address(local[0] if local else None, remote[0])
    if len(tokens) != 1:
        raise bad
    return family, Address(tokens[0])


def _address_text(address: Address) -> str:
    if address.remote is None:
        return address.local or ""
    if address.local is None:
        return f"{_ARROW} {address.remote}"
    return f"{address.local} {_ARROW} {address.remote}"


def _unit_rows(unit: LogicalUnit) -> list[list[str]]:
    cells = [
        (family.name if i == 0 else "", _address_text(address))
        for family in unit.families
        for i, address in enumerate(family.addresses or (Address(),))
    ] or [("", "")]
    return [
        [unit.name, unit.admin, unit.link, *cells[0]],
        *(["", "", "", *cell] for cell in cells[1:]),
    ]


def render_interfaces_terse(report: InterfacesTerse) -> str:
    """Return a one-line count followed by the interface table."""
    rows: list[list[str]] = []
    for iface in report.interfaces:
        known = iface.admin is not None and iface.link is not None
        if known and (iface.is_down or not report.down_only):
            rows.append([iface.name, iface.admin or "", iface.link or "", "", ""])
        for unit in iface.units:
            rows.extend(_unit_rows(unit))

    if report.down_only:
        if not rows:
            return "Nothing is admin up with link down."
        physical = sum(iface.is_down for iface in report.interfaces)
        logical = sum(len(iface.units) for iface in report.interfaces)
        count = f"Admin up with link down: {physical} physical, {logical} logical"
    else:
        seen = [i for i in report.interfaces if i.admin is not None]
        count = (
            f"Physical interfaces: {len(seen)}"
            f"  up: {sum(i.admin == 'up' and i.link == 'up' for i in seen)}"
            f"  link down: {sum(i.is_down for i in seen)}"
            f"  admin down: {sum(i.admin == 'down' for i in seen)}"
        )
    table = format_table(["INTERFACE", "ADMIN", "LINK", "FAMILY", "ADDRESS"], rows)
    return f"{count}\n\n{table}"


@register(
    name="interfaces-terse",
    command="show interfaces terse",
    render=render_interfaces_terse,
    filters={
        "down": Filter(
            help="show only what is admin up with link down",
            apply=only_down,
        )
    },
)
def parse_interfaces_terse(text: str) -> InterfacesTerse:
    """Parse Junos ``show interfaces terse`` output.

    The column header is optional, so output cut down with ``| match`` still
    parses. Raises ParseError if the text holds no interface lines, or a
    line after the first one cannot be read.
    """
    lines = text.splitlines()
    start = next(
        (
            i
            for i, line in enumerate(lines)
            if _HEADER_RE.match(line) or _INTERFACE_RE.match(line)
        ),
        None,
    )
    if start is None:
        raise ParseError(
            "not 'show interfaces terse' output: "
            "no 'Interface  Admin  Link' header or interface lines found"
        )

    # physical: name -> (admin, link). units: parent name -> its units, each
    # (name, admin, link, families) with family = (name, addresses). These
    # are frozen into dataclasses at the end.
    physical: dict[str, tuple[str, str]] = {}
    units: dict[str, list[tuple[str, str, str, list[tuple[str, list[Address]]]]]] = {}
    families: list[tuple[str, list[Address]]] | None = None

    for lineno, line in enumerate(lines[start:], start=start + 1):
        tokens = line.split()
        if (
            not tokens
            or PROMPT_RE.match(line)
            or _HEADER_RE.match(line)
            or _MORE_RE.match(line)
        ):
            continue

        if line[0].isspace():
            if families is None:
                raise ParseError(
                    f"line {lineno}: address line without a logical unit "
                    f"above it: {line.strip()!r}"
                )
            family, address = _family_and_address(tokens, lineno, line)
            if family is not None:
                families.append((family, []))
            if address is not None:
                if not families:
                    raise ParseError(
                        f"line {lineno}: address without a protocol family: "
                        f"{line.strip()!r}"
                    )
                families[-1][1].append(address)
            continue

        if not _INTERFACE_RE.match(line):
            raise ParseError(f"line {lineno}: cannot read {line.strip()!r}")
        name, admin, link = tokens[:3]
        parent, dot, _ = name.rpartition(".")
        if not dot:
            if len(tokens) > 3:
                raise ParseError(f"line {lineno}: cannot read {line.strip()!r}")
            physical[name] = (admin, link)
            units.setdefault(name, [])
            families = None
            continue

        families = []
        family, address = _family_and_address(tokens[3:], lineno, line)
        if family is not None:
            families.append((family, [address] if address is not None else []))
        elif address is not None:
            raise ParseError(
                f"line {lineno}: address without a protocol family: {line.strip()!r}"
            )
        units.setdefault(parent, []).append((name, admin, link, families))

    interfaces = []
    for name, unit_list in units.items():
        state = physical.get(name)
        interfaces.append(
            PhysicalInterface(
                name=name,
                admin=state[0] if state else None,
                link=state[1] if state else None,
                units=tuple(
                    LogicalUnit(
                        name=unit_name,
                        admin=unit_admin,
                        link=unit_link,
                        families=tuple(
                            Family(family_name, tuple(addresses))
                            for family_name, addresses in unit_families
                        ),
                    )
                    for unit_name, unit_admin, unit_link, unit_families in unit_list
                ),
            )
        )
    return InterfacesTerse(interfaces=tuple(interfaces))
