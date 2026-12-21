import dataclasses
import io
import json
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.optics import (
    Breach,
    OpticsLane,
    OpticsPort,
    OpticsReport,
    Thresholds,
    find_breaches,
    only_warnings,
    parse_optics,
)
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
HEALTHY = DATA / "optics_10g_healthy.txt"
LOW_RX = DATA / "optics_100g_low_rx_lane.txt"
NO_OPTIC = DATA / "optics_no_optic.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [HEALTHY, LOW_RX, NO_OPTIC]


def load(*paths: Path) -> OpticsReport:
    return parse_optics("\n".join(p.read_text(encoding="utf-8") for p in paths))


# --- healthy 10G sample ---------------------------------------------------


def test_healthy_10g_port() -> None:
    (port,) = load(HEALTHY).ports
    assert port == OpticsPort(
        name="xe-0/1/2",
        diagnostics_available=True,
        temperature_c=34.0,
        lanes=(
            OpticsLane(
                lane=0,
                bias_ma=6.524,
                tx_power_dbm=-2.35,
                tx_power_mw=0.5821,
                rx_power_dbm=-3.36,
                rx_power_mw=0.4613,
            ),
        ),
        bias_thresholds_ma=Thresholds(4.0, 5.0, 10.8, 11.8),
        tx_power_thresholds_dbm=Thresholds(-11.31, -7.30, -1.51, 1.50),
        rx_power_thresholds_dbm=Thresholds(-20.00, -18.01, -1.00, 1.00),
        temperature_thresholds_c=Thresholds(-13.0, -8.0, 73.0, 78.0),
    )
    assert not port.at_or_past_warning


# --- 100G sample with one low Rx lane -------------------------------------


def test_100g_port_has_four_lanes() -> None:
    (port,) = load(LOW_RX).ports
    assert port.name == "et-0/0/1"
    assert port.temperature_c == 38.0
    assert [
        (lane.lane, lane.tx_power_dbm, lane.rx_power_dbm, lane.bias_ma)
        for lane in port.lanes
    ] == [
        (0, 0.30, -1.65, 7.264),
        (1, 0.52, -1.21, 7.108),
        (2, 0.11, -14.69, 6.986),
        (3, 0.41, -1.88, 7.342),
    ]
    assert port.lanes[2].rx_power_mw == 0.0340


def test_100g_thresholds_come_from_the_module_lines() -> None:
    (port,) = load(LOW_RX).ports
    assert port.bias_thresholds_ma == Thresholds(4.0, 5.0, 12.0, 13.0)
    assert port.tx_power_thresholds_dbm == Thresholds(-8.01, -5.00, 3.00, 5.00)
    assert port.rx_power_thresholds_dbm == Thresholds(-16.99, -13.98, 3.00, 5.00)
    assert port.temperature_thresholds_c == Thresholds(-5.0, 0.0, 70.0, 75.0)


def test_100g_low_rx_lane_is_a_warning_not_an_alarm() -> None:
    (port,) = load(LOW_RX).ports
    assert port.breaches == (Breach("rx_power", 2, "warning", "low", -14.69, -13.98),)
    assert port.at_or_past_warning


def test_100g_optic_flags_are_kept_per_lane() -> None:
    (port,) = load(LOW_RX).ports
    assert port.flags_on == ()
    assert [lane.flags_on for lane in port.lanes] == [
        (),
        (),
        ("Laser receiver power low warning",),
        (),
    ]


# --- port with no optic ---------------------------------------------------


def test_no_optic_port() -> None:
    (port,) = load(NO_OPTIC).ports
    assert port == OpticsPort(name="xe-0/1/5", diagnostics_available=False)
    assert not port.at_or_past_warning


# --- several ports and damaged output -------------------------------------


def test_joined_samples_give_every_port_in_order() -> None:
    report = load(HEALTHY, LOW_RX, NO_OPTIC)
    assert [p.name for p in report.ports] == ["xe-0/1/2", "et-0/0/1", "xe-0/1/5"]
    assert report.ports[0] == load(HEALTHY).ports[0]
    assert report.ports[1] == load(LOW_RX).ports[0]


def test_windows_line_endings_are_accepted() -> None:
    text = LOW_RX.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_optics(text) == load(LOW_RX)


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            report = parse_optics("\n".join(lines[:end]))
        except ParseError:
            assert end < 2  # Only before the Physical interface line.
        else:
            assert report.ports


@pytest.mark.parametrize("path", SAMPLES)
def test_dropping_any_single_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for skip in range(len(lines)):
        try:
            parse_optics("\n".join(lines[:skip] + lines[skip + 1 :]))
        except ParseError:
            assert lines[skip].startswith("Physical interface:")


def test_missing_lines_are_left_empty() -> None:
    (port,) = parse_optics(
        "Physical interface: xe-0/0/0\n"
        "    Laser output power                        :  0.5821 mW / -2.35 dBm\n"
        "    Laser rx power low warning threshold      :  0.0158 mW / -18.01 dBm\n"
    ).ports
    assert port.temperature_c is None
    assert port.lanes == (OpticsLane(lane=0, tx_power_dbm=-2.35, tx_power_mw=0.5821),)
    assert port.rx_power_thresholds_dbm == Thresholds(low_warning=-18.01)
    assert port.breaches == ()


def test_odd_values_are_left_empty() -> None:
    (port,) = parse_optics(
        "Physical interface: xe-0/0/0\n"
        "    Laser bias current                        :  lots\n"
        "    Laser output power                        :  -2.35 dBm\n"
        "    Module temperature                        :  hot\n"
        "    Laser rx power low alarm threshold        :  N/A\n"
    ).ports
    assert port.lanes == (OpticsLane(lane=0),)
    assert port.temperature_c is None
    assert port.rx_power_thresholds_dbm == Thresholds()


# --- no light and threshold checks ----------------------------------------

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


def test_no_light_is_an_rx_alarm() -> None:
    (port,) = parse_optics(NO_LIGHT).ports
    (lane,) = port.lanes
    assert (lane.rx_power_dbm, lane.rx_power_mw) == (None, 0.0)
    assert port.breaches == (Breach("rx_power", 0, "alarm", "low", None, -20.00),)
    assert port.flags_on == ("Laser rx power low alarm",)


def test_no_light_json_is_valid_json() -> None:
    report = parse_optics(NO_LIGHT)
    text = json.dumps(dataclasses.asdict(report), allow_nan=False)
    assert json.loads(text)["ports"][0]["breaches"][0]["value"] is None


LIMITS = Thresholds(low_alarm=-10.0, low_warning=-8.0, high_warning=1.0, high_alarm=2.0)


@pytest.mark.parametrize(
    ("rx", "expected"),
    [
        (-5.0, None),
        (-7.99, None),
        (-8.0, ("warning", "low")),
        (-9.5, ("warning", "low")),
        (-10.0, ("alarm", "low")),
        (-30.0, ("alarm", "low")),
        (0.99, None),
        (1.0, ("warning", "high")),
        (2.0, ("alarm", "high")),
    ],
)
def test_find_breaches_at_or_past_a_threshold(
    rx: float, expected: tuple[str, str] | None
) -> None:
    port = OpticsPort(
        name="x",
        lanes=(OpticsLane(lane=1, rx_power_dbm=rx),),
        rx_power_thresholds_dbm=LIMITS,
    )
    found = [(b.level, b.side) for b in find_breaches(port)]
    assert found == ([] if expected is None else [expected])


def test_find_breaches_checks_tx_bias_and_temperature() -> None:
    port = OpticsPort(
        name="x",
        temperature_c=74.0,
        temperature_thresholds_c=Thresholds(-5.0, 0.0, 70.0, 75.0),
        lanes=(OpticsLane(lane=3, tx_power_dbm=-9.0, bias_ma=12.5),),
        tx_power_thresholds_dbm=Thresholds(-8.01, -5.0, 3.0, 5.0),
        bias_thresholds_ma=Thresholds(4.0, 5.0, 12.0, 13.0),
    )
    assert find_breaches(port) == (
        Breach("temperature", None, "warning", "high", 74.0, 70.0),
        Breach("tx_power", 3, "alarm", "low", -9.0, -8.01),
        Breach("bias", 3, "warning", "high", 12.5, 12.0),
    )


def test_missing_thresholds_never_breach() -> None:
    port = OpticsPort(name="x", lanes=(OpticsLane(lane=0, rx_power_dbm=-40.0),))
    assert find_breaches(port) == ()


def test_optic_flag_alone_counts_as_at_or_past_warning() -> None:
    port = OpticsPort(name="x", flags_on=("Module voltage high warning",))
    assert port.at_or_past_warning


# --- the warn filter ------------------------------------------------------


def test_only_warnings_keeps_the_low_rx_port() -> None:
    report = load(HEALTHY, LOW_RX, NO_OPTIC)
    filtered = only_warnings(report)
    assert [p.name for p in filtered.ports] == ["et-0/0/1"]
    assert filtered.warn_only
    assert not report.warn_only


@pytest.mark.parametrize("path", [HEALTHY, NO_OPTIC])
def test_only_warnings_drops_healthy_and_empty_ports(path: Path) -> None:
    assert only_warnings(load(path)).ports == ()


# --- errors ---------------------------------------------------------------

REJECT = "not 'show interfaces diagnostics optics' output"


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match=REJECT):
        load(RANDOM)


@pytest.mark.parametrize(
    "name",
    [
        "interfaces_extensive_errors.txt",
        "interfaces_terse_mx.txt",
        "bgp_neighbor_healthy.txt",
    ],
)
def test_other_command_output_is_rejected(name: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        load(DATA / name)


@pytest.mark.parametrize("text", ["", "\n\n", "  Physical interface: xe-0/0/0\n"])
def test_text_without_a_port_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match=REJECT):
        parse_optics(text)


# --- registration and CLI -------------------------------------------------


def test_registered_as_optics() -> None:
    discover_parsers()
    info = registry.get("optics")
    assert info.command == "show interfaces diagnostics optics"
    assert info.func is parse_optics
    assert info.render is not None
    assert list(info.filters) == ["warn"]


def test_cli_text_for_healthy_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "optics", str(HEALTHY)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "xe-0/1/2  ok",
        "  Temperature: 34 C",
        "",
        "  LANE  TX DBM  RX DBM  BIAS MA",
        "  0     -2.35   -3.36   6.524",
        "",
        "  THRESHOLD  LOW ALARM  LOW WARN  HIGH WARN  HIGH ALARM",
        "  Tx dBm     -11.31     -7.30     -1.51      1.50",
        "  Rx dBm     -20.00     -18.01    -1.00      1.00",
        "  Bias mA    4.000      5.000     10.800     11.800",
        "  Temp C     -13        -8        73         78",
    ]


def test_cli_text_for_low_rx_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "optics", str(LOW_RX)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:4] == [
        "et-0/0/1  WARNING",
        "  ! Lane 2 Rx power -14.69 dBm is at or below the low warning "
        "threshold (-13.98 dBm)",
        "  ! Optic flag on: Lane 2 Laser receiver power low warning",
        "  Temperature: 38 C",
    ]
    assert "  2     0.11    -14.69  6.986" in lines
    assert "  Rx dBm     -16.99     -13.98    3.00       5.00" in lines


def test_cli_text_for_no_optic_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "optics", str(NO_OPTIC)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "xe-0/1/5  no diagnostics",
        "  No optical diagnostics: no optic, or a module without DOM.",
    ]


def test_cli_text_for_no_light(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "dark.txt"
    path.write_text(NO_LIGHT)
    assert main(["parse", "optics", str(path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == [
        "xe-0/0/7  ALARM",
        "  ! Lane 0 Rx power no light is at or below the low alarm "
        "threshold (-20.00 dBm)",
        "  ! Optic flag on: Laser rx power low alarm",
    ]
    assert "  0     -2.35   -Inf    6.100" in lines


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "optics", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape_for_no_optic(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "optics", str(NO_OPTIC), "--format", "json"]) == 0
    empty = {
        "low_alarm": None,
        "low_warning": None,
        "high_warning": None,
        "high_alarm": None,
    }
    assert json.loads(capsys.readouterr().out) == {
        "ports": [
            {
                "name": "xe-0/1/5",
                "diagnostics_available": False,
                "temperature_c": None,
                "lanes": [],
                "bias_thresholds_ma": empty,
                "tx_power_thresholds_dbm": empty,
                "rx_power_thresholds_dbm": empty,
                "temperature_thresholds_c": empty,
                "flags_on": [],
                "breaches": [],
            }
        ],
        "warn_only": False,
    }


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(LOW_RX.read_text(encoding="utf-8")))
    assert main(["parse", "optics", "-"]) == 0
    assert capsys.readouterr().out.startswith("et-0/0/1  WARNING\n")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "optics", str(RANDOM), "--format", fmt]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: {REJECT}: "
        "no 'Physical interface: <name>' line found\n"
    )


def all_samples_file(tmp_path: Path) -> Path:
    path = tmp_path / "all.txt"
    path.write_text("\n".join(p.read_text(encoding="utf-8") for p in SAMPLES))
    return path


@pytest.mark.parametrize("order", ["after", "before"])
def test_cli_warn_flag_shows_only_the_low_rx_port(
    order: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = str(all_samples_file(tmp_path))
    tail = [path, "--warn"] if order == "after" else ["--warn", path]
    assert main(["parse", "optics", *tail]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.startswith("et-0/0/1  WARNING\n")
    assert "xe-0/1/2" not in captured.out
    assert "xe-0/1/5" not in captured.out


def test_cli_warn_flag_when_every_port_is_fine(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "optics", str(HEALTHY), "--warn"]) == 0
    assert capsys.readouterr().out == "No ports at or past a warning threshold.\n"


def test_cli_json_with_warn_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = str(all_samples_file(tmp_path))
    assert main(["parse", "optics", path, "--format", "json", "--warn"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["warn_only"] is True
    (port,) = data["ports"]
    assert port["name"] == "et-0/0/1"
    assert port["breaches"] == [
        {
            "metric": "rx_power",
            "lane": 2,
            "level": "warning",
            "side": "low",
            "value": -14.69,
            "threshold": -13.98,
        }
    ]


def test_cli_warn_flag_is_refused_by_other_parsers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["parse", "interfaces-errors", str(DATA / "interfaces_extensive_clean.txt")]
    assert main([*args, "--warn"]) == 2
    assert "has no --warn option" in capsys.readouterr().err


def test_cli_parse_help_describes_the_warn_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "--warn optics: show only ports at or past a warning or alarm" in out
