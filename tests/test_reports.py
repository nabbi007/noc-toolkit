import io
from pathlib import Path

import pytest

import noctk.reports
from noctk.cli import main, run_report
from noctk.parsers.optics import (
    Breach,
    OpticsLane,
    OpticsPort,
    OpticsReport,
    Thresholds,
    parse_optics,
)
from noctk.registry import ParseError
from noctk.reports import REPORTS, optics_message, report_optics

DATA = Path(__file__).parent / "data"
HEALTHY = DATA / "optics_10g_healthy.txt"
LOW_RX = DATA / "optics_100g_low_rx_lane.txt"
NO_OPTIC = DATA / "optics_no_optic.txt"
RANDOM = DATA / "random_text.txt"

LOW_RX_LINE = (
    "et-0/0/1: Lane 0 Tx 0.30 dBm, Rx -1.65 dBm; Lane 1 Tx 0.52 dBm, Rx -1.21 dBm; "
    "Lane 2 Tx 0.11 dBm, Rx -14.69 dBm; Lane 3 Tx 0.41 dBm, Rx -1.88 dBm. "
    "Lane 2 Rx crossed the low warning threshold (-13.98 dBm)."
)

NO_LIGHT = """\
Physical interface: xe-0/0/7
    Laser bias current                        :  6.100 mA
    Laser output power                        :  0.5821 mW / -2.35 dBm
    Module temperature                        :  31 degrees C / 88 degrees F
    Receiver signal average optical power     :  0.0000 mW / - Inf dBm
    Laser rx power low alarm                  :  On
    Laser rx power low alarm threshold        :  0.0100 mW / -20.00 dBm
    Laser rx power low warning threshold      :  0.0158 mW / -18.01 dBm
"""


def text_of(*paths: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in paths)


# --- one sample at a time -------------------------------------------------


def test_low_rx_sample_is_one_line_with_every_lane() -> None:
    assert report_optics(text_of(LOW_RX)) == LOW_RX_LINE


def test_healthy_sample_says_nothing_is_wrong_in_one_line() -> None:
    assert report_optics(text_of(HEALTHY)) == (
        "No optics at or past a warning threshold on xe-0/1/2."
    )


def test_no_optic_sample_does_not_claim_the_port_is_fine() -> None:
    assert report_optics(text_of(NO_OPTIC)) == (
        "No optical diagnostics on xe-0/1/5, so no power levels."
    )


# --- several ports --------------------------------------------------------


def test_only_the_port_past_a_warning_gets_a_line() -> None:
    assert report_optics(text_of(HEALTHY, LOW_RX, NO_OPTIC)) == LOW_RX_LINE


def test_nothing_wrong_names_the_ports_with_and_without_diagnostics() -> None:
    assert report_optics(text_of(HEALTHY, NO_OPTIC)) == (
        "No optics at or past a warning threshold on xe-0/1/2; "
        "no optical diagnostics on xe-0/1/5."
    )


def test_one_line_per_flagged_port() -> None:
    lines = report_optics(text_of(LOW_RX) + "\n" + NO_LIGHT).splitlines()
    assert [line.split(":")[0] for line in lines] == ["et-0/0/1", "xe-0/0/7"]


# --- no light, single lane and other crossings ----------------------------


def test_no_light_single_lane_port() -> None:
    assert report_optics(NO_LIGHT) == (
        "xe-0/0/7: Tx -2.35 dBm, Rx no light. "
        "Rx crossed the low alarm threshold (-20.00 dBm)."
    )


def test_no_light_on_one_lane_of_four() -> None:
    lanes = tuple(
        OpticsLane(lane=n, tx_power_dbm=0.3, rx_power_dbm=-1.5) for n in range(4)
    )
    dark = OpticsLane(lane=1, tx_power_dbm=0.3, rx_power_dbm=None, rx_power_mw=0.0)
    port = OpticsPort(
        name="et-0/0/2",
        lanes=(lanes[0], dark, *lanes[2:]),
        breaches=(Breach("rx_power", 1, "alarm", "low", None, -16.99),),
    )
    line = optics_message(OpticsReport((port,)))
    assert "Lane 1 Tx 0.30 dBm, Rx no light;" in line
    assert line.endswith("Lane 1 Rx crossed the low alarm threshold (-16.99 dBm).")


def test_tx_bias_and_temperature_crossings_on_one_line() -> None:
    port = OpticsPort(
        name="et-0/0/3",
        temperature_c=74.0,
        lanes=(
            OpticsLane(lane=0, tx_power_dbm=0.1, rx_power_dbm=-2.0),
            OpticsLane(lane=1, tx_power_dbm=-9.0, rx_power_dbm=-2.1, bias_ma=12.5),
        ),
        breaches=(
            Breach("temperature", None, "warning", "high", 74.0, 70.0),
            Breach("tx_power", 1, "alarm", "low", -9.0, -8.01),
            Breach("bias", 1, "warning", "high", 12.5, 12.0),
        ),
    )
    assert optics_message(OpticsReport((port,))) == (
        "et-0/0/3: Lane 0 Tx 0.10 dBm, Rx -2.00 dBm; "
        "Lane 1 Tx -9.00 dBm, Rx -2.10 dBm. "
        "Module temperature 74 C crossed the high warning threshold (70 C); "
        "Lane 1 Tx crossed the low alarm threshold (-8.01 dBm); "
        "Lane 1 laser bias 12.500 mA crossed the high warning threshold (12.000 mA)."
    )


def test_optic_flag_without_a_crossing_is_passed_on() -> None:
    port = OpticsPort(
        name="xe-0/0/9",
        lanes=(OpticsLane(lane=0, tx_power_dbm=-2.0, rx_power_dbm=-3.0),),
        flags_on=("Module voltage high warning",),
    )
    assert optics_message(OpticsReport((port,))) == (
        "xe-0/0/9: Tx -2.00 dBm, Rx -3.00 dBm. "
        "Optic reports: Module voltage high warning."
    )


def test_missing_readings_say_n_a() -> None:
    port = OpticsPort(
        name="xe-0/0/1",
        lanes=(OpticsLane(lane=0, rx_power_dbm=-25.0),),
        rx_power_thresholds_dbm=Thresholds(low_alarm=-20.0),
        breaches=(Breach("rx_power", 0, "alarm", "low", -25.0, -20.0),),
    )
    assert optics_message(OpticsReport((port,))).startswith(
        "xe-0/0/1: Tx n/a, Rx -25.00 dBm."
    )


# --- reuse of the parser --------------------------------------------------


def test_report_parses_the_text_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def counting(text: str) -> OpticsReport:
        calls.append(text)
        return parse_optics(text)

    monkeypatch.setattr(noctk.reports, "parse_optics", counting)
    text = text_of(LOW_RX)
    assert report_optics(text) == LOW_RX_LINE
    assert calls == [text]


def test_random_text_raises_the_parsers_error() -> None:
    with pytest.raises(ParseError, match="not 'show interfaces diagnostics optics'"):
        report_optics(text_of(RANDOM))


def test_reports_table() -> None:
    assert REPORTS["optics"] is report_optics
    assert list(REPORTS) == ["optics"]


# --- CLI ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (LOW_RX, LOW_RX_LINE),
        (HEALTHY, "No optics at or past a warning threshold on xe-0/1/2."),
        (NO_OPTIC, "No optical diagnostics on xe-0/1/5, so no power levels."),
    ],
)
def test_cli_report_for_each_sample(
    path: Path, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["report", "optics", str(path)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == expected + "\n"


def test_cli_report_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text_of(LOW_RX)))
    assert main(["report", "optics", "-"]) == 0
    assert capsys.readouterr().out == LOW_RX_LINE + "\n"


def test_cli_report_random_text_is_one_error_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["report", "optics", str(RANDOM)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: not 'show interfaces diagnostics optics' "
        "output: no 'Physical interface: <name>' line found\n"
    )


def test_cli_report_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "nope.txt"
    assert main(["report", "optics", str(missing)]) == 2
    assert capsys.readouterr().err.startswith(
        f"noctk: error: {missing}: cannot read file:"
    )


def test_cli_unknown_report_is_refused_by_argparse(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["report", "bgp", str(LOW_RX)])
    assert exc.value.code == 2
    assert "invalid choice: 'bgp'" in capsys.readouterr().err


def test_run_report_unknown_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_report("bgp", str(LOW_RX)) == 2
    assert capsys.readouterr().err == (
        "noctk: error: no report named 'bgp' (available: optics)\n"
    )


def test_cli_report_help_lists_optics(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["report", "--help"])
    assert exc.value.code == 0
    assert "report to write: optics" in " ".join(capsys.readouterr().out.split())
