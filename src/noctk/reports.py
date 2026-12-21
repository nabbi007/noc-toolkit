"""Plain-text messages built from parsed router output, for pasting to others.

Each report takes the raw command output, runs the matching parser once and
turns its result into a few plain sentences. ``noctk report`` offers every
report in REPORTS.
"""

from collections.abc import Callable

from noctk.parsers.optics import (
    Breach,
    OpticsLane,
    OpticsPort,
    OpticsReport,
    only_warnings,
    parse_optics,
)

_UNITS = {"tx_power": "dBm", "rx_power": "dBm", "bias": "mA", "temperature": "C"}
_DIGITS = {"tx_power": 2, "rx_power": 2, "bias": 3, "temperature": 0}


def _dbm(dbm: float | None, mw: float | None) -> str:
    if dbm is None and mw == 0:
        return "no light"
    return "n/a" if dbm is None else f"{dbm:.2f} dBm"


def _lane_text(lane: OpticsLane, label: bool) -> str:
    tx = _dbm(lane.tx_power_dbm, lane.tx_power_mw)
    rx = _dbm(lane.rx_power_dbm, lane.rx_power_mw)
    prefix = f"Lane {lane.lane} " if label else ""
    return f"{prefix}Tx {tx}, Rx {rx}"


def _crossing_text(breach: Breach, label: bool) -> str:
    unit, digits = _UNITS[breach.metric], _DIGITS[breach.metric]
    where = f"Lane {breach.lane} " if label and breach.lane is not None else ""
    if breach.metric in ("tx_power", "rx_power"):
        # The reading itself is already on the line with its lane.
        what = "Tx" if breach.metric == "tx_power" else "Rx"
    else:
        name = "laser bias" if breach.metric == "bias" else "module temperature"
        value = "n/a" if breach.value is None else f"{breach.value:.{digits}f} {unit}"
        what = f"{name} {value}"
    return (
        f"{where}{what} crossed the {breach.side} {breach.level} threshold "
        f"({breach.threshold:.{digits}f} {unit})"
    )


def _port_line(port: OpticsPort) -> str:
    label = len(port.lanes) > 1
    readings = "; ".join(_lane_text(lane, label) for lane in port.lanes)
    parts = [f"{port.name}: {readings or 'no Tx/Rx readings'}."]
    if port.breaches:
        crossings = "; ".join(_crossing_text(b, label) for b in port.breaches)
        parts.append(f"{crossings[0].upper()}{crossings[1:]}.")
    else:
        # Nothing crossed a threshold the parser reads (voltage, say), but the
        # optic itself raised a flag: pass that on as printed.
        flags = [*port.flags_on]
        flags += [f"Lane {lane.lane} {f}" for lane in port.lanes for f in lane.flags_on]
        parts.append(f"Optic reports: {'; '.join(flags)}.")
    return " ".join(parts)


def optics_message(report: OpticsReport) -> str:
    """One line per port at or past a warning; one line in all if none are."""
    flagged = only_warnings(report).ports
    if flagged:
        return "\n".join(_port_line(port) for port in flagged)
    fine = [p.name for p in report.ports if p.diagnostics_available]
    blind = [p.name for p in report.ports if not p.diagnostics_available]
    if not fine:
        return f"No optical diagnostics on {', '.join(blind)}, so no power levels."
    line = f"No optics at or past a warning threshold on {', '.join(fine)}"
    if blind:
        line += f"; no optical diagnostics on {', '.join(blind)}"
    return line + "."


def report_optics(text: str) -> str:
    """Parse ``show interfaces diagnostics optics`` output and describe it."""
    return optics_message(parse_optics(text))


REPORTS: dict[str, Callable[[str], str]] = {"optics": report_optics}
"""Report name to function: raw command output in, message out. Each function
raises ParseError if the output is not what its parser expects."""
