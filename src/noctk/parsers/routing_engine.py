"""Parser for Junos ``show chassis routing-engine``.

The output is one block per Routing Engine, each starting with a
``Routing Engine status:`` line. A chassis with RE slots prints the slot
and mastership first; a fixed box such as an MX80 prints neither::

    Routing Engine status:
      Slot 0:
        Current state                  Master
        Temperature                 33 degrees C / 91 degrees F
        Memory utilization          23 percent
        5 sec CPU utilization:
          User                       4 percent
          ...
          Idle                      92 percent
        Uptime                         98 days, 8 hours, 27 minutes, 14 seconds
        Last reboot reason             0x1:power cycle/failure

Newer releases print four CPU blocks (5 sec, 1 min, 5 min, 15 min); older
ones print a single ``CPU utilization:`` block. "CPU used" is 100 minus idle
from the 1 min block, falling back to 5 sec and then to that single block.
Lines the parser does not know are ignored, and anything missing is left as
None.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from noctk.registry import Filter, FilterValueError, ParseError, register
from noctk.render import format_table

DEFAULT_BUSY_PERCENT = 80.0

_START_RE = re.compile(r"^\s*Routing Engine status:\s*$")
_SLOT_RE = re.compile(r"^\s*Slot\s+(\d+):\s*$")
_STATE_RE = re.compile(r"^\s*Current state\s+(\S.*?)\s*$")
_TEMPERATURE_RE = re.compile(r"^\s*Temperature\s+(-?\d+)\s+degrees C\b")
_CPU_TEMPERATURE_RE = re.compile(r"^\s*CPU temperature\s+(-?\d+)\s+degrees C\b")
_MEMORY_RE = re.compile(r"^\s*Memory utilization\s+(\d+)\s+percent\b")
# Some platforms print ``Total memory  2048 MB Max  717 MB used ( 35 percent)``.
_TOTAL_MEMORY_RE = re.compile(r"^\s*Total memory\s.*\(\s*(\d+)\s+percent\s*\)")
_CPU_BLOCK_RE = re.compile(r"^\s*(?:(\d+)\s+(sec|min)\s+)?CPU utilization:\s*$")
_CPU_FIELD_RE = re.compile(
    r"^\s*(User|Background|Kernel|Interrupt|Idle)\s+(\d+)\s+percent\b"
)
_UPTIME_RE = re.compile(r"^\s*Uptime\s+(\S.*?)\s*$")
_UPTIME_PART_RE = re.compile(r"^(\d+) (day|hour|minute|second)s?$")
_REBOOT_RE = re.compile(r"^\s*Last reboot reason\s+(\S.*?)\s*$")
_MODEL_RE = re.compile(r"^\s*Model\s+(\S.*?)\s*$")
_START_TIME_RE = re.compile(r"^\s*Start time\s+(\S.*?)\s*$")

_UNIT_SECONDS = {"day": 86400, "hour": 3600, "minute": 60, "second": 1}


@dataclass(frozen=True, slots=True)
class CpuSplit:
    """One ``CPU utilization:`` block, in percent."""

    user: int | None = None
    background: int | None = None
    kernel: int | None = None
    interrupt: int | None = None
    idle: int | None = None

    @property
    def used(self) -> int | None:
        """Percent not idle; None if the block holds no figure to tell."""
        if self.idle is not None:
            return 100 - self.idle
        parts = [self.user, self.background, self.kernel, self.interrupt]
        known = [p for p in parts if p is not None]
        return sum(known) if known else None


@dataclass(frozen=True, slots=True)
class RoutingEngine:
    slot: int | None = None
    """None on a box that prints no ``Slot`` line (a single fixed RE)."""
    mastership: str | None = None
    """``Current state`` as printed: ``Master``, ``Backup``, ``Present``...
    None on a box that does not print it."""
    cpu_5sec: CpuSplit | None = None
    cpu_1min: CpuSplit | None = None
    cpu_5min: CpuSplit | None = None
    cpu_15min: CpuSplit | None = None
    memory_used_percent: int | None = None
    temperature_c: int | None = None
    """The RE board temperature."""
    cpu_temperature_c: int | None = None
    uptime_seconds: int | None = None
    last_reboot_reason: str | None = None
    """As printed, such as ``0x1:power cycle/failure``."""
    model: str | None = None
    start_time: str | None = None
    """When the RE booted, as printed: ``2026-09-14 03:20:01 UTC``."""
    cpu: CpuSplit | None = None
    """The single ``CPU utilization:`` block older releases print, which
    names no interval. None when the blocks are per interval."""
    cpu_used_percent: int | None = field(init=False)
    """Percent of CPU not idle: from the 1 min average if the output has
    it, else the 5 sec reading, else the block with no interval. Worked out
    from the blocks above, so it cannot be passed in."""
    cpu_used_from: str | None = field(init=False)
    """Which block cpu_used_percent is from: ``1 min``, ``5 sec`` or
    ``no interval``; None when there is no CPU figure at all."""

    def __post_init__(self) -> None:
        used, source = None, None
        for label, split in (
            ("1 min", self.cpu_1min),
            ("5 sec", self.cpu_5sec),
            ("no interval", self.cpu),
        ):
            if split is not None and split.used is not None:
                used, source = split.used, label
                break
        # The class is frozen, so the two derived fields are set this way.
        object.__setattr__(self, "cpu_used_percent", used)
        object.__setattr__(self, "cpu_used_from", source)

    def is_busy(self, percent: float = DEFAULT_BUSY_PERCENT) -> bool:
        """True if CPU in use or memory in use is at or above ``percent``.

        A reading the output does not have never counts as busy.
        """
        readings = (self.cpu_used_percent, self.memory_used_percent)
        return any(r is not None and r >= percent for r in readings)


@dataclass(frozen=True, slots=True)
class RoutingEngineReport:
    routing_engines: tuple[RoutingEngine, ...]
    busy_percent: float | None = None
    """The threshold only_busy() filtered with; None if it has not run."""


def only_busy(
    report: RoutingEngineReport, percent: float = DEFAULT_BUSY_PERCENT
) -> RoutingEngineReport:
    """Keep only the REs with CPU or memory at or above ``percent``."""
    if not 0 <= percent <= 100:
        raise FilterValueError(f"{percent:g} is not a percentage between 0 and 100")
    kept = tuple(re_ for re_ in report.routing_engines if re_.is_busy(percent))
    return RoutingEngineReport(routing_engines=kept, busy_percent=percent)


def parse_uptime(text: str) -> int | None:
    """Convert ``98 days, 8 hours, 27 minutes, 14 seconds`` to seconds.

    Any of the four parts may be missing. Returns None for anything else.
    """
    seconds = 0
    seen: set[str] = set()
    for part in text.split(","):
        match = _UPTIME_PART_RE.match(part.strip())
        if match is None or match.group(2) in seen:
            return None
        seen.add(match.group(2))
        seconds += int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    return seconds


def _first(lines: Sequence[str], pattern: re.Pattern[str]) -> str | None:
    """Return group 1 of the first line that matches, else None."""
    for line in lines:
        match = pattern.match(line)
        if match is not None:
            return match.group(1)
    return None


def _int(text: str | None) -> int | None:
    return None if text is None else int(text)


def _cpu_blocks(lines: Sequence[str]) -> dict[str, CpuSplit]:
    """Read every CPU block, by interval: ``5 sec``, ``1 min``... or ``""``."""
    blocks: dict[str, dict[str, int]] = {}
    current: dict[str, int] | None = None
    for line in lines:
        start = _CPU_BLOCK_RE.match(line)
        if start is not None:
            interval = f"{start.group(1)} {start.group(2)}" if start.group(1) else ""
            current = blocks.setdefault(interval, {})
            continue
        if current is None:
            continue
        field = _CPU_FIELD_RE.match(line)
        if field is not None:
            current.setdefault(field.group(1).lower(), int(field.group(2)))
        elif line.strip():
            current = None  # The block ended; later lines belong to the RE.
    return {interval: CpuSplit(**values) for interval, values in blocks.items()}


def _parse_routing_engine(lines: Sequence[str]) -> RoutingEngine:
    """Build one RE from the lines after its ``Routing Engine status:``."""
    cpu = _cpu_blocks(lines)
    uptime = _first(lines, _UPTIME_RE)
    memory = _first(lines, _MEMORY_RE) or _first(lines, _TOTAL_MEMORY_RE)
    return RoutingEngine(
        slot=_int(_first(lines, _SLOT_RE)),
        mastership=_first(lines, _STATE_RE),
        cpu_5sec=cpu.get("5 sec"),
        cpu_1min=cpu.get("1 min"),
        cpu_5min=cpu.get("5 min"),
        cpu_15min=cpu.get("15 min"),
        memory_used_percent=_int(memory),
        temperature_c=_int(_first(lines, _TEMPERATURE_RE)),
        cpu_temperature_c=_int(_first(lines, _CPU_TEMPERATURE_RE)),
        uptime_seconds=None if uptime is None else parse_uptime(uptime),
        last_reboot_reason=_first(lines, _REBOOT_RE),
        model=_first(lines, _MODEL_RE),
        start_time=_first(lines, _START_TIME_RE),
        cpu=cpu.get(""),
    )


# --- text output ------------------------------------------------------------


def _text(value: object, suffix: str = "") -> str:
    return "-" if value is None else f"{value}{suffix}"


def _uptime_text(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{seconds}s ({days}d {hours:02}:{minutes:02}:{secs:02})"


def _cpu_used_text(engine: RoutingEngine) -> str:
    if engine.cpu_used_percent is None:
        return "-"
    return f"{engine.cpu_used_percent}% ({engine.cpu_used_from})"


def _title(engine: RoutingEngine, percent: float) -> str:
    name = "RE" if engine.slot is None else f"RE{engine.slot}"
    state = "" if engine.mastership is None else f"  {engine.mastership}"
    busy = "  BUSY" if engine.is_busy(percent) else ""
    return f"{name}{state}{busy}"


def _render_routing_engine(engine: RoutingEngine, percent: float) -> str:
    rows = [
        ("CPU used", _cpu_used_text(engine)),
        ("Memory used", _text(engine.memory_used_percent, "%")),
        ("Temperature", _text(engine.temperature_c, " C")),
        ("CPU temperature", _text(engine.cpu_temperature_c, " C")),
        ("Uptime", _uptime_text(engine.uptime_seconds)),
        ("Start time", _text(engine.start_time)),
        ("Last reboot", _text(engine.last_reboot_reason)),
        ("Model", _text(engine.model)),
    ]
    width = max(len(label) for label, _ in rows) + 1
    lines = [_title(engine, percent)]
    lines += [f"  {label + ':':<{width}}  {value}" for label, value in rows]
    splits = [
        (label, split)
        for label, split in (
            ("5 sec", engine.cpu_5sec),
            ("1 min", engine.cpu_1min),
            ("5 min", engine.cpu_5min),
            ("15 min", engine.cpu_15min),
            ("no interval", engine.cpu),
        )
        if split is not None
    ]
    if splits:
        table = format_table(
            ["CPU %", "USER", "BACKGROUND", "KERNEL", "INTERRUPT", "IDLE"],
            [
                [
                    label,
                    _text(split.user),
                    _text(split.background),
                    _text(split.kernel),
                    _text(split.interrupt),
                    _text(split.idle),
                ]
                for label, split in splits
            ],
        )
        lines += ["", *(f"  {line}" for line in table.splitlines())]
    return "\n".join(lines)


def render_routing_engine(report: RoutingEngineReport) -> str:
    """Return one plain-text block per Routing Engine."""
    percent = report.busy_percent
    if percent is not None and not report.routing_engines:
        return f"No Routing Engine at or above {percent:g}% CPU or memory."
    if percent is None:
        percent = DEFAULT_BUSY_PERCENT
    return "\n\n".join(
        _render_routing_engine(engine, percent) for engine in report.routing_engines
    )


@register(
    name="routing-engine",
    command="show chassis routing-engine",
    render=render_routing_engine,
    filters={
        "busy": Filter(
            help=(
                "show only Routing Engines with CPU or memory at or above "
                f"NUMBER percent (default {DEFAULT_BUSY_PERCENT:g})"
            ),
            apply=only_busy,
            default=DEFAULT_BUSY_PERCENT,
        )
    },
)
def parse_routing_engine(text: str) -> RoutingEngineReport:
    """Parse Junos ``show chassis routing-engine`` for one or more REs.

    Raises ParseError if the text holds no ``Routing Engine status:`` line.
    Inside a Routing Engine, missing or unknown lines never raise.
    """
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if _START_RE.match(line):
            blocks.append([])
        elif blocks:
            blocks[-1].append(line)
    if not blocks:
        raise ParseError(
            "not 'show chassis routing-engine' output: "
            "no 'Routing Engine status:' line found"
        )
    return RoutingEngineReport(tuple(_parse_routing_engine(block) for block in blocks))
