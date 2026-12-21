"""Parser for Junos ``show interfaces diagnostics optics``.

The output is one block per port, each starting with a bare
``Physical interface: <name>`` line, then ``Label  :  value`` lines::

    Physical interface: xe-0/1/2
        Laser bias current                        :  6.524 mA
        Laser output power                        :  0.5821 mW / -2.35 dBm
        Module temperature                        :  34 degrees C / 93 degrees F
        Receiver signal average optical power     :  0.4613 mW / -3.36 dBm
        Laser rx power low warning                :  Off
        Laser rx power low warning threshold      :  0.0158 mW / -18.01 dBm

Single-lane optics (SFP, SFP+) print the bias and power readings straight
under the port; they become lane 0. Multi-lane optics (QSFP) print module
readings and thresholds first, then a ``Lane <n>`` block per lane. A port
with no optic, or with a module that has no diagnostics (such as a DAC
cable), prints ``Optical diagnostics  :  N/A`` instead.

Lines the parser does not know, voltage among them, are ignored; a reading
or threshold that is missing is left as None.
"""

import dataclasses
import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from noctk.registry import Filter, ParseError, register
from noctk.render import format_table

_PORT_RE = re.compile(r"^Physical interface:\s*(\S+)\s*$")
_LANE_RE = re.compile(r"^\s*Lane\s+(\d+)\s*$")
_FIELD_RE = re.compile(r"^\s+(\S.*?)\s*:\s*(.*?)\s*$")
_NUMBER_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*(?:mA|degrees C\b)")
_POWER_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*mW\s*/\s*(-\s*Inf|-?\d+(?:\.\d+)?)\s*dBm$", re.IGNORECASE
)
_THRESHOLD_RE = re.compile(r"^(.*?) (high|low) (alarm|warning) threshold$")

# Labels Junos uses for each reading, lowercased.
_BIAS = "laser bias current"
_TX = "laser output power"
_RX_READINGS = ("laser receiver power", "receiver signal average optical power")
_TEMPERATURE = "module temperature"
_THRESHOLD_METRICS = {
    _BIAS: "bias",
    _TX: "tx_power",
    "laser rx power": "rx_power",
    "laser receiver power": "rx_power",
    _TEMPERATURE: "temperature",
}


@dataclass(frozen=True, slots=True)
class Thresholds:
    """The four limits the optic sets for one reading."""

    low_alarm: float | None = None
    low_warning: float | None = None
    high_warning: float | None = None
    high_alarm: float | None = None


@dataclass(frozen=True, slots=True)
class OpticsLane:
    lane: int
    """Lane number as Junos prints it; 0 for a single-lane optic."""
    bias_ma: float | None = None
    """Laser bias current in mA."""
    tx_power_dbm: float | None = None
    """None when missing, and also for no light (``- Inf dBm``): see tx_power_mw."""
    tx_power_mw: float | None = None
    rx_power_dbm: float | None = None
    """None when missing, and also for no light (``- Inf dBm``): see rx_power_mw."""
    rx_power_mw: float | None = None
    flags_on: tuple[str, ...] = ()
    """Alarm and warning flags the optic raised for this lane, as printed."""


@dataclass(frozen=True, slots=True)
class Breach:
    """A reading at or past one of its thresholds."""

    metric: str
    """``tx_power``, ``rx_power``, ``bias`` or ``temperature``."""
    lane: int | None
    """None for temperature, which is read per module."""
    level: str
    """``warning`` or ``alarm``: the worst threshold reached."""
    side: str
    """``low`` or ``high``."""
    value: float | None
    """The reading; None means no light at all (``- Inf dBm``)."""
    threshold: float


@dataclass(frozen=True, slots=True)
class OpticsPort:
    name: str
    diagnostics_available: bool = True
    """False when Junos printed ``Optical diagnostics : N/A`` or no readings:
    no optic in the port, or a module without diagnostics."""
    temperature_c: float | None = None
    lanes: tuple[OpticsLane, ...] = ()
    bias_thresholds_ma: Thresholds = Thresholds()
    tx_power_thresholds_dbm: Thresholds = Thresholds()
    rx_power_thresholds_dbm: Thresholds = Thresholds()
    temperature_thresholds_c: Thresholds = Thresholds()
    flags_on: tuple[str, ...] = ()
    """Module-level alarm and warning flags the optic raised, as printed."""
    breaches: tuple[Breach, ...] = ()
    """Readings at or past a threshold; the parser fills it in with
    find_breaches()."""

    @property
    def at_or_past_warning(self) -> bool:
        """True if a reading is at or past a threshold, or the optic raised a flag."""
        return bool(
            self.breaches or self.flags_on or any(lane.flags_on for lane in self.lanes)
        )


@dataclass(frozen=True, slots=True)
class OpticsReport:
    ports: tuple[OpticsPort, ...]
    warn_only: bool = False
    """True when only_warnings() has removed the ports with nothing to report."""


def only_warnings(report: OpticsReport) -> OpticsReport:
    """Keep only the ports with a reading at or past a warning threshold."""
    kept = tuple(port for port in report.ports if port.at_or_past_warning)
    return OpticsReport(ports=kept, warn_only=True)


def _check(
    metric: str,
    lane: int | None,
    value: float | None,
    limits: Thresholds,
) -> Breach | None:
    """Compare one reading with its thresholds; alarms win over warnings."""
    if value is None:
        return None
    for level, side, threshold in (
        ("alarm", "low", limits.low_alarm),
        ("alarm", "high", limits.high_alarm),
        ("warning", "low", limits.low_warning),
        ("warning", "high", limits.high_warning),
    ):
        if threshold is None:
            continue
        if value <= threshold if side == "low" else value >= threshold:
            shown = None if math.isinf(value) else value
            return Breach(metric, lane, level, side, shown, threshold)
    return None


def _dbm_for_check(dbm: float | None, mw: float | None) -> float | None:
    """The dBm to compare: ``- Inf`` (0 mW, no light) is below any threshold."""
    if dbm is None and mw == 0:
        return -math.inf
    return dbm


def find_breaches(port: OpticsPort) -> tuple[Breach, ...]:
    """Return every reading of ``port`` at or past one of its thresholds."""
    checks: list[Breach | None] = [
        _check("temperature", None, port.temperature_c, port.temperature_thresholds_c)
    ]
    for lane in port.lanes:
        checks += [
            _check(
                "tx_power",
                lane.lane,
                _dbm_for_check(lane.tx_power_dbm, lane.tx_power_mw),
                port.tx_power_thresholds_dbm,
            ),
            _check(
                "rx_power",
                lane.lane,
                _dbm_for_check(lane.rx_power_dbm, lane.rx_power_mw),
                port.rx_power_thresholds_dbm,
            ),
            _check("bias", lane.lane, lane.bias_ma, port.bias_thresholds_ma),
        ]
    return tuple(breach for breach in checks if breach is not None)


def _number(text: str) -> float | None:
    """Read ``6.524 mA`` or ``-13 degrees C / 9 degrees F``."""
    match = _NUMBER_RE.match(text)
    return float(match.group(1)) if match else None


def _power(text: str) -> tuple[float | None, float | None]:
    """Read ``0.4613 mW / -3.36 dBm`` as (dBm, mW); ``- Inf`` dBm is None."""
    match = _POWER_RE.match(text)
    if match is None:
        return None, None
    dbm = match.group(2)
    mw = float(match.group(1))
    return (None if "inf" in dbm.lower() else float(dbm)), mw


def _fields(lines: Sequence[str]) -> Iterator[tuple[int | None, str, str]]:
    """Yield (lane, lowercased label, value) for each ``Label : value`` line.

    The lane is None until the first ``Lane <n>`` line.
    """
    lane: int | None = None
    for line in lines:
        start = _LANE_RE.match(line)
        if start is not None:
            lane = int(start.group(1))
            continue
        field = _FIELD_RE.match(line)
        if field is not None:
            yield lane, field.group(1).lower(), field.group(2)


def _parse_port(lines: Sequence[str]) -> OpticsPort:
    """Build one port; ``lines[0]`` is its ``Physical interface:`` line."""
    header = _PORT_RE.match(lines[0])
    assert header is not None
    readings: dict[int | None, dict[str, str]] = {}
    flags: dict[int | None, list[str]] = {}
    limits: dict[str, dict[str, float | None]] = {}
    not_available = False

    for lane, label, value in _fields(lines[1:]):
        if label == "optical diagnostics" and value.upper() == "N/A":
            not_available = True
        elif value in ("On", "Off"):
            if value == "On":
                flags.setdefault(lane, []).append(label[0].upper() + label[1:])
        elif threshold := _THRESHOLD_RE.match(label):
            metric = _THRESHOLD_METRICS.get(threshold.group(1))
            if metric is None:
                continue
            key = f"{threshold.group(2)}_{threshold.group(3)}"
            number = _power(value)[0] if metric.endswith("_power") else _number(value)
            limits.setdefault(metric, {}).setdefault(key, number)
        else:
            readings.setdefault(lane, {}).setdefault(label, value)

    module = readings.get(None, {})
    lane_numbers = sorted(n for n in readings.keys() | flags.keys() if n is not None)
    if lane_numbers:
        lane_values = [(n, readings.get(n, {}), flags.get(n, [])) for n in lane_numbers]
    elif {_BIAS, _TX, *_RX_READINGS} & module.keys():
        # Single-lane optic: its readings sit under the port, and its flags
        # stay with the port.
        lane_values = [(0, module, [])]
    else:
        lane_values = []

    lanes = []
    for number, values, lane_flags in lane_values:
        rx_text = next((values[k] for k in _RX_READINGS if k in values), "")
        tx_dbm, tx_mw = _power(values.get(_TX, ""))
        rx_dbm, rx_mw = _power(rx_text)
        lanes.append(
            OpticsLane(
                lane=number,
                bias_ma=_number(values.get(_BIAS, "")),
                tx_power_dbm=tx_dbm,
                tx_power_mw=tx_mw,
                rx_power_dbm=rx_dbm,
                rx_power_mw=rx_mw,
                flags_on=tuple(lane_flags),
            )
        )

    port = OpticsPort(
        name=header.group(1),
        diagnostics_available=not not_available and bool(readings or limits),
        temperature_c=_number(module.get(_TEMPERATURE, "")),
        lanes=tuple(lanes),
        bias_thresholds_ma=Thresholds(**limits.get("bias", {})),
        tx_power_thresholds_dbm=Thresholds(**limits.get("tx_power", {})),
        rx_power_thresholds_dbm=Thresholds(**limits.get("rx_power", {})),
        temperature_thresholds_c=Thresholds(**limits.get("temperature", {})),
        flags_on=tuple(flags.get(None, ())),
    )
    return dataclasses.replace(port, breaches=find_breaches(port))


# --- text output ------------------------------------------------------------

_METRIC_NAMES = {
    "tx_power": ("Tx power", "dBm"),
    "rx_power": ("Rx power", "dBm"),
    "bias": ("Laser bias", "mA"),
    "temperature": ("Temperature", "C"),
}


def _fmt(value: float | None, digits: int) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _dbm_text(dbm: float | None, mw: float | None) -> str:
    if dbm is None and mw == 0:
        return "-Inf"
    return _fmt(dbm, 2)


def _breach_text(breach: Breach) -> str:
    name, unit = _METRIC_NAMES[breach.metric]
    where = "" if breach.lane is None else f"Lane {breach.lane} "
    digits = 0 if breach.metric == "temperature" else 2 if unit == "dBm" else 3
    value = "no light" if breach.value is None else f"{breach.value:.{digits}f} {unit}"
    direction = "below" if breach.side == "low" else "above"
    return (
        f"{where}{name} {value} is at or {direction} the {breach.side} "
        f"{breach.level} threshold ({breach.threshold:.{digits}f} {unit})"
    )


def _status(port: OpticsPort) -> str:
    if not port.diagnostics_available:
        return "no diagnostics"
    if any(b.level == "alarm" for b in port.breaches):
        return "ALARM"
    return "WARNING" if port.at_or_past_warning else "ok"


def _render_port(port: OpticsPort) -> str:
    lines = [f"{port.name}  {_status(port)}"]
    if not port.diagnostics_available:
        lines.append("  No optical diagnostics: no optic, or a module without DOM.")
        return "\n".join(lines)
    lines += [f"  ! {_breach_text(b)}" for b in port.breaches]
    raised = [*port.flags_on]
    raised += [f"Lane {lane.lane} {f}" for lane in port.lanes for f in lane.flags_on]
    lines += [f"  ! Optic flag on: {flag}" for flag in raised]

    lines.append(f"  Temperature: {_fmt(port.temperature_c, 0)} C")
    if port.lanes:
        lanes = format_table(
            ["LANE", "TX DBM", "RX DBM", "BIAS MA"],
            [
                [
                    str(lane.lane),
                    _dbm_text(lane.tx_power_dbm, lane.tx_power_mw),
                    _dbm_text(lane.rx_power_dbm, lane.rx_power_mw),
                    _fmt(lane.bias_ma, 3),
                ]
                for lane in port.lanes
            ],
        )
        lines += ["", *(f"  {line}" for line in lanes.splitlines())]

    limits = format_table(
        ["THRESHOLD", "LOW ALARM", "LOW WARN", "HIGH WARN", "HIGH ALARM"],
        [
            [label, *(_fmt(v, digits) for v in dataclasses.astuple(t))]
            for label, t, digits in (
                ("Tx dBm", port.tx_power_thresholds_dbm, 2),
                ("Rx dBm", port.rx_power_thresholds_dbm, 2),
                ("Bias mA", port.bias_thresholds_ma, 3),
                ("Temp C", port.temperature_thresholds_c, 0),
            )
        ],
    )
    lines += ["", *(f"  {line}" for line in limits.splitlines())]
    return "\n".join(lines)


def render_optics(report: OpticsReport) -> str:
    """Return one plain-text block per port."""
    if report.warn_only and not report.ports:
        return "No ports at or past a warning threshold."
    return "\n\n".join(_render_port(port) for port in report.ports)


@register(
    name="optics",
    command="show interfaces diagnostics optics",
    render=render_optics,
    filters={
        "warn": Filter(
            help="show only ports at or past a warning or alarm threshold",
            apply=only_warnings,
        )
    },
)
def parse_optics(text: str) -> OpticsReport:
    """Parse Junos ``show interfaces diagnostics optics`` for one or more ports.

    Raises ParseError if the text holds no ``Physical interface: <name>``
    line on its own. Inside a port, missing or unknown lines never raise.
    """
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if _PORT_RE.match(line):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    if not blocks:
        raise ParseError(
            "not 'show interfaces diagnostics optics' output: "
            "no 'Physical interface: <name>' line found"
        )
    return OpticsReport(tuple(_parse_port(block) for block in blocks))
