"""Parser for the error side of Junos ``show interfaces extensive``.

The output is one block per physical interface, each starting with a
``Physical interface:`` line. Only the identity of the interface and its
error counters are read; traffic, queue and logical-unit details are
ignored. Which lines and counters appear depends on the interface type and
the Junos release, so every field except the name is optional: anything
missing is left as None.
"""

import dataclasses
import re
from collections.abc import Sequence
from dataclasses import dataclass

from noctk.junos import parse_age
from noctk.registry import Filter, ParseError, register

_PHYSICAL_RE = re.compile(r"^Physical interface:\s*([^\s,]+)(?:\s*,\s*(.*))?$")
_LOGICAL_RE = re.compile(r"^\s*Logical interface\s")
_LINK_RE = re.compile(r"Physical link is (Up|Down)\b")
_DESCRIPTION_RE = re.compile(r"^\s+Description:\s*(.*?)\s*$")
_SPEED_RE = re.compile(r"\bSpeed:\s*([^,]+?)\s*(?:,|$)")
_LAST_FLAPPED_RE = re.compile(r"^\s+Last flapped\s*:\s*(.*?)\s*$")
_LAST_CLEARED_RE = re.compile(r"^\s+Statistics last cleared\s*:\s*(.*?)\s*$")
_AGO_RE = re.compile(r"\((.*?)\s+ago\)")
_CRC_RE = re.compile(r"^\s+CRC/Align errors\s+(\d+)(?:\s+(\d+))?\s*$")
_COUNTER_RE = re.compile(r"([A-Za-z][A-Za-z0-9 /-]*?):\s*(\d+)")


@dataclass(frozen=True, slots=True)
class InputErrors:
    """Counters from the ``Input errors:`` block."""

    errors: int | None = None
    drops: int | None = None
    framing_errors: int | None = None
    runts: int | None = None
    giants: int | None = None
    policed_discards: int | None = None
    l3_incompletes: int | None = None
    l2_channel_errors: int | None = None
    l2_mismatch_timeouts: int | None = None
    fifo_errors: int | None = None
    resource_errors: int | None = None


@dataclass(frozen=True, slots=True)
class OutputErrors:
    """Counters from the ``Output errors:`` block."""

    carrier_transitions: int | None = None
    errors: int | None = None
    drops: int | None = None
    collisions: int | None = None
    aged_packets: int | None = None
    fifo_errors: int | None = None
    hs_link_crc_errors: int | None = None
    mtu_errors: int | None = None
    resource_errors: int | None = None


@dataclass(frozen=True, slots=True)
class InterfaceErrors:
    name: str
    admin: str | None = None
    """``up`` (Enabled) or ``down`` (Administratively down)."""
    link: str | None = None
    """``up`` or ``down``."""
    description: str | None = None
    speed: str | None = None
    """As Junos printed it, such as ``100Gbps`` or ``1000mbps``."""
    last_flapped: str | None = None
    """The whole value as printed, ``Never`` included; None if missing."""
    last_flapped_seconds: int | None = None
    """Seconds between the last flap and the moment the output was taken;
    None when the port never flapped or the age was not understood."""
    statistics_last_cleared: str | None = None
    """As printed, ``Never`` included: the counters count from this moment."""
    input_errors: InputErrors | None = None
    """None when the output has no ``Input errors:`` block."""
    output_errors: OutputErrors | None = None
    crc_errors_in: int | None = None
    """Receive ``CRC/Align errors`` from the MAC statistics."""
    crc_errors_out: int | None = None

    @property
    def has_nonzero_counter(self) -> bool:
        """True if any error or CRC counter is above zero.

        Counters the output does not have count as zero.
        """
        counts: list[int | None] = [self.crc_errors_in, self.crc_errors_out]
        for block in (self.input_errors, self.output_errors):
            if block is not None:
                counts.extend(dataclasses.astuple(block))
        return any(counts)


@dataclass(frozen=True, slots=True)
class InterfaceErrorsReport:
    interfaces: tuple[InterfaceErrors, ...]
    nonzero_only: bool = False
    """True when only_nonzero() has removed the ports with nothing counted."""


def only_nonzero(report: InterfaceErrorsReport) -> InterfaceErrorsReport:
    """Keep only the ports that have at least one counter above zero."""
    kept = tuple(i for i in report.interfaces if i.has_nonzero_counter)
    return InterfaceErrorsReport(interfaces=kept, nonzero_only=True)


def _first(lines: Sequence[str], pattern: re.Pattern[str]) -> re.Match[str] | None:
    for line in lines:
        match = pattern.search(line)
        if match is not None:
            return match
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _error_block[T: (InputErrors, OutputErrors)](
    lines: Sequence[str], heading: str, cls: type[T]
) -> T | None:
    """Read the ``Name: number`` pairs indented under ``heading``."""
    known = {f.name for f in dataclasses.fields(cls)}
    for i, line in enumerate(lines):
        if line.strip() != heading:
            continue
        values: dict[str, int] = {}
        for follow in lines[i + 1 :]:
            if not follow.strip() or _indent(follow) <= _indent(line):
                break
            for label, number in _COUNTER_RE.findall(follow):
                key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
                if key in known:
                    values.setdefault(key, int(number))
        return cls(**values)
    return None


def _parse_interface(lines: Sequence[str]) -> InterfaceErrors:
    """Build one interface; ``lines[0]`` is its ``Physical interface:`` line."""
    header = _PHYSICAL_RE.match(lines[0])
    assert header is not None
    name, rest = header.group(1), header.group(2) or ""
    admin = None
    if "Administratively down" in rest:
        admin = "down"
    elif "Enabled" in rest:
        admin = "up"
    link = _LINK_RE.search(rest)

    # Stop at the first logical unit so its lines are not mistaken for the
    # physical interface's.
    end = next((i for i, line in enumerate(lines) if _LOGICAL_RE.match(line)), None)
    body = lines[1:end]

    description = _first(body, _DESCRIPTION_RE)
    speed = _first(body, _SPEED_RE)
    flapped = _first(body, _LAST_FLAPPED_RE)
    cleared = _first(body, _LAST_CLEARED_RE)
    crc = _first(body, _CRC_RE)

    last_flapped = (flapped.group(1) or None) if flapped else None
    ago = _AGO_RE.search(last_flapped) if last_flapped else None

    return InterfaceErrors(
        name=name,
        admin=admin,
        link=link.group(1).lower() if link else None,
        description=(description.group(1) or None) if description else None,
        speed=speed.group(1) if speed else None,
        last_flapped=last_flapped,
        last_flapped_seconds=parse_age(ago.group(1)) if ago else None,
        statistics_last_cleared=(cleared.group(1) or None) if cleared else None,
        input_errors=_error_block(body, "Input errors:", InputErrors),
        output_errors=_error_block(body, "Output errors:", OutputErrors),
        crc_errors_in=int(crc.group(1)) if crc else None,
        crc_errors_out=int(crc.group(2)) if crc and crc.group(2) else None,
    )


def _label(field_name: str) -> str:
    words = field_name.replace("_", " ")
    for lower, upper in (("l3", "L3"), ("l2", "L2"), ("fifo", "FIFO"), ("crc", "CRC")):
        words = re.sub(rf"\b{lower}\b", upper, words)
    words = words.replace("hs link", "HS link").replace("mtu", "MTU")
    return words[0].upper() + words[1:]


def _counters_text(block: InputErrors | OutputErrors | None) -> str:
    """List the non-zero counters; say so if all are zero or absent."""
    if block is None:
        return "-"
    counts = dataclasses.asdict(block)
    nonzero = [f"{_label(name)} {value}" for name, value in counts.items() if value]
    if nonzero:
        return ", ".join(nonzero)
    return "all zero" if any(v is not None for v in counts.values()) else "-"


def _crc_text(iface: InterfaceErrors) -> str:
    if iface.crc_errors_in is None and iface.crc_errors_out is None:
        return "-"
    if not iface.crc_errors_in and not iface.crc_errors_out:
        return "all zero"
    parts = []
    if iface.crc_errors_in:
        parts.append(f"Receive {iface.crc_errors_in}")
    if iface.crc_errors_out:
        parts.append(f"Transmit {iface.crc_errors_out}")
    return ", ".join(parts)


def _render_interface(iface: InterfaceErrors) -> str:
    if iface.last_flapped is None:
        flapped = "-"
    elif iface.last_flapped_seconds is None:
        flapped = iface.last_flapped
    else:
        flapped = f"{iface.last_flapped} = {iface.last_flapped_seconds}s"
    rows = [
        ("Description", iface.description or "-"),
        ("Speed", iface.speed or "-"),
        ("Last flapped", flapped),
        ("Stats cleared", iface.statistics_last_cleared or "-"),
        ("Input errors", _counters_text(iface.input_errors)),
        ("Output errors", _counters_text(iface.output_errors)),
        ("CRC errors", _crc_text(iface)),
    ]
    width = max(len(label) for label, _ in rows) + 1
    state = f"admin {iface.admin or '-'}, link {iface.link or '-'}"
    return "\n".join(
        [f"{iface.name}  {state}"]
        + [f"  {label + ':':<{width}}  {value}" for label, value in rows]
    )


def render_interfaces_errors(report: InterfaceErrorsReport) -> str:
    """Return one plain-text block per interface, non-zero counters only."""
    if report.nonzero_only and not report.interfaces:
        return "No ports with non-zero counters."
    return "\n\n".join(_render_interface(iface) for iface in report.interfaces)


@register(
    name="interfaces-errors",
    command="show interfaces extensive",
    render=render_interfaces_errors,
    filters={
        "nonzero": Filter(
            help="hide ports where every counter is zero",
            apply=only_nonzero,
        )
    },
)
def parse_interfaces_errors(text: str) -> InterfaceErrorsReport:
    """Parse the error counters out of Junos ``show interfaces extensive``.

    Handles any number of interfaces in one text. Raises ParseError if the
    text holds no physical interface at all. Inside an interface, missing or
    unknown lines never raise.
    """
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if _PHYSICAL_RE.match(line):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    if not blocks:
        raise ParseError(
            "not 'show interfaces extensive' output: "
            "no 'Physical interface: <name>' line found"
        )
    return InterfaceErrorsReport(tuple(_parse_interface(block) for block in blocks))
