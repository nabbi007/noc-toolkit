"""Parser for Junos ``show chassis alarms`` and ``show system alarms``.

Both commands print the same table::

    3 alarms currently active
    Alarm time               Class  Description
    2026-12-21 06:42:17 UTC  Major  Fan Tray 1 Fan 3 Failed

or ``No alarms currently active``. Hardware alarms (fans, power, FPCs) come
from ``show chassis alarms``; software ones (licenses, the rescue
configuration) from ``show system alarms``.

A text can hold several outputs pasted one after the other. Each
``user@host> show ... alarms`` prompt line names the command for the output
under it; output pasted without its prompt line has no command. Output under
a prompt for any other command is skipped. Rows on their own, as left by
``| match Major``, are read as well.

Inside an alarm output every line must be a row: a line the parser cannot
read raises ParseError rather than risk dropping an alarm.
"""

import re
from dataclasses import dataclass

from noctk.registry import Filter, ParseError, register
from noctk.render import format_table

CHASSIS = "show chassis alarms"
SYSTEM = "show system alarms"

_COMMAND_PROMPT_RE = re.compile(r"^\S+@\S+[>#%]\s*(.*?)\s*$")
_BANNER_RE = re.compile(r"^\{.*\}\s*$")
_MORE_RE = re.compile(r"^---\(more")
_COUNT_RE = re.compile(r"^\s*(\d+|No) alarms? currently active\s*$")
_HEADER_RE = re.compile(r"^\s*Alarm time\s+Class\s+Description\s*$")
_ROW_RE = re.compile(
    r"^\s*(?P<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"
    r"(?: (?!Major\b|Minor\b)[A-Za-z][\w+:-]*)?)"
    r"\s+(?P<alarm_class>Major|Minor)\s+(?P<description>\S.*?)\s*$"
)


@dataclass(frozen=True, slots=True)
class Alarm:
    time: str
    """As printed, time zone included: ``2026-12-21 06:42:17 UTC``."""
    alarm_class: str
    """The Class column: ``Major`` or ``Minor``."""
    description: str
    command: str | None
    """``show chassis alarms`` or ``show system alarms``; None when the
    output was pasted without its prompt line."""

    @property
    def is_major(self) -> bool:
        return self.alarm_class == "Major"


@dataclass(frozen=True, slots=True)
class AlarmOutput:
    """The output of one alarms command."""

    command: str | None
    reported_count: int | None
    """What the box said in ``N alarms currently active``: 0 for ``No
    alarms currently active``, None when that line is missing."""
    alarms: tuple[Alarm, ...] = ()


@dataclass(frozen=True, slots=True)
class AlarmsReport:
    outputs: tuple[AlarmOutput, ...]
    major_only: bool = False
    """True when only_major() has removed the Minor alarms."""

    @property
    def alarms(self) -> tuple[Alarm, ...]:
        """Every alarm of every output, in order."""
        return tuple(alarm for output in self.outputs for alarm in output.alarms)


def only_major(report: AlarmsReport) -> AlarmsReport:
    """Keep only the Major alarms, and the outputs that hold one."""
    outputs = []
    for output in report.outputs:
        major = tuple(alarm for alarm in output.alarms if alarm.is_major)
        if major:
            outputs.append(AlarmOutput(output.command, output.reported_count, major))
    return AlarmsReport(outputs=tuple(outputs), major_only=True)


def command_name(command: str) -> str | None:
    """Return the full alarms command ``command`` stands for, else None.

    Understands what Junos accepts: abbreviations such as ``sh chas al`` and
    pipes such as ``| no-more``.
    """
    words = command.split("|")[0].split()
    if len(words) != 3:
        return None
    show, area, alarms = (word.lower() for word in words)
    if len(show) < 2 or not "show".startswith(show):
        return None
    if len(alarms) < 2 or not "alarms".startswith(alarms):
        return None
    if len(area) >= 3 and "chassis".startswith(area):
        return CHASSIS
    if len(area) >= 3 and "system".startswith(area):
        return SYSTEM
    return None


class _Builder:
    """Collects the outputs while the lines are read."""

    def __init__(self) -> None:
        self.outputs: list[AlarmOutput] = []
        self.command: str | None = None
        """Command named by the last prompt line."""
        self.reading = True
        """False under a prompt for some other command."""
        self.open: tuple[int | None, list[Alarm]] | None = None
        """Reported count and alarms of the output being read."""
        self.has_header = False

    def close(self) -> None:
        if self.open is not None:
            count, alarms = self.open
            self.outputs.append(AlarmOutput(self.command, count, tuple(alarms)))
        self.open, self.has_header = None, False

    def start(self, count: int | None) -> None:
        self.close()
        self.open = (count, [])


def _parse(text: str) -> list[AlarmOutput]:
    out = _Builder()
    for lineno, line in enumerate(text.splitlines(), start=1):
        prompt = _COMMAND_PROMPT_RE.match(line)
        if prompt is not None:
            out.close()
            typed = prompt.group(1)
            out.command = command_name(typed)
            out.reading = not typed or out.command is not None
            continue
        if not out.reading or not line.strip():
            continue
        if _BANNER_RE.match(line) or _MORE_RE.match(line):
            continue
        if count := _COUNT_RE.match(line):
            out.start(0 if count.group(1) == "No" else int(count.group(1)))
        elif _HEADER_RE.match(line):
            if out.open is None or out.has_header or out.open[1]:
                out.start(None)
            out.has_header = True
        elif row := _ROW_RE.match(line):
            if out.open is None:
                out.start(None)  # Rows alone, as ``| match`` leaves them.
            assert out.open is not None
            out.open[1].append(
                Alarm(
                    time=row["time"],
                    alarm_class=row["alarm_class"],
                    description=row["description"],
                    command=out.command,
                )
            )
        elif out.open is not None:
            raise ParseError(f"line {lineno}: cannot read {line.strip()!r}")
    out.close()
    return out.outputs


# --- text output ------------------------------------------------------------


def _alarms(n: int) -> str:
    return f"{n} alarm" if n == 1 else f"{n} alarms"


def _heading(output: AlarmOutput, major_only: bool) -> str:
    name = output.command or "Alarms (no command line)"
    listed, reported = len(output.alarms), output.reported_count
    if major_only:
        if reported is None:
            return f"{name}: {listed} Major"
        return f"{name}: {listed} Major of {_alarms(reported)} active"
    if reported is None:
        return f"{name}: {_alarms(listed)} listed"
    if reported == 0 and listed == 0:
        return f"{name}: no alarms active"
    heading = f"{name}: {_alarms(reported)} active"
    if listed != reported:
        heading += f", {listed} listed (output may be cut off)"
    return heading


def _render_output(output: AlarmOutput, major_only: bool) -> str:
    lines = [_heading(output, major_only)]
    if output.alarms:
        table = format_table(
            ["TIME", "CLASS", "DESCRIPTION"],
            [[a.time, a.alarm_class, a.description] for a in output.alarms],
        )
        lines += [f"  {line}" for line in table.splitlines()]
    return "\n".join(lines)


def render_alarms(report: AlarmsReport) -> str:
    """Return one plain-text block per command output."""
    if report.major_only and not report.outputs:
        return "No Major alarms."
    return "\n\n".join(_render_output(o, report.major_only) for o in report.outputs)


@register(
    name="alarms",
    command=f"{CHASSIS} / {SYSTEM}",
    render=render_alarms,
    filters={
        "major": Filter(
            help="show only Major alarms",
            apply=only_major,
        )
    },
)
def parse_alarms(text: str) -> AlarmsReport:
    """Parse Junos ``show chassis alarms`` or ``show system alarms``.

    Handles either command, or several outputs pasted one after the other.
    Raises ParseError if the text holds no alarm output, or a line inside
    one cannot be read.
    """
    outputs = _parse(text)
    if not outputs:
        raise ParseError(
            f"not '{CHASSIS}' or '{SYSTEM}' output: no 'alarms currently "
            "active' line, 'Alarm time  Class  Description' header or alarm "
            "rows found"
        )
    return AlarmsReport(outputs=tuple(outputs))
