import dataclasses
import io
import json
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.interfaces_errors import (
    InputErrors,
    InterfaceErrors,
    InterfaceErrorsReport,
    OutputErrors,
    only_nonzero,
    parse_interfaces_errors,
)
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
CLEAN = DATA / "interfaces_extensive_clean.txt"
ERRORS = DATA / "interfaces_extensive_errors.txt"
BUNDLE = DATA / "interfaces_extensive_bundle.txt"
RANGE = DATA / "interfaces_extensive_range.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [CLEAN, ERRORS, BUNDLE, RANGE]

DAY = 86400


def load(path: Path) -> InterfaceErrorsReport:
    return parse_interfaces_errors(path.read_text(encoding="utf-8"))


# --- clean 100G sample ----------------------------------------------------


def test_clean_100g_port() -> None:
    (iface,) = load(CLEAN).interfaces
    assert iface == InterfaceErrors(
        name="et-0/2/0",
        admin="up",
        link="up",
        description="CORE: mx-core2-lab et-0/1/0",
        speed="100Gbps",
        last_flapped="2026-09-14 03:22:10 UTC (13w6d 08:41 ago)",
        last_flapped_seconds=(13 * 7 + 6) * DAY + 8 * 3600 + 41 * 60,
        statistics_last_cleared="Never",
        input_errors=InputErrors(
            errors=0,
            drops=0,
            framing_errors=0,
            runts=0,
            giants=None,
            policed_discards=0,
            l3_incompletes=0,
            l2_channel_errors=0,
            l2_mismatch_timeouts=0,
            fifo_errors=0,
            resource_errors=0,
        ),
        output_errors=OutputErrors(
            carrier_transitions=1,
            errors=0,
            drops=0,
            collisions=0,
            aged_packets=0,
            fifo_errors=0,
            hs_link_crc_errors=0,
            mtu_errors=0,
            resource_errors=0,
        ),
        crc_errors_in=0,
        crc_errors_out=0,
    )


# --- errors sample --------------------------------------------------------


def test_errors_port_identity() -> None:
    (iface,) = load(ERRORS).interfaces
    assert (iface.name, iface.admin, iface.link) == ("xe-0/1/2", "up", "up")
    assert iface.description == "PROVIDER-X circuit LAB-10G-0042 to mx-core2-lab"
    assert iface.speed == "10Gbps"


def test_errors_port_input_errors() -> None:
    (iface,) = load(ERRORS).interfaces
    assert iface.input_errors == InputErrors(
        errors=1204,
        drops=0,
        framing_errors=1204,
        runts=3,
        policed_discards=12,
        l3_incompletes=0,
        l2_channel_errors=0,
        l2_mismatch_timeouts=0,
        fifo_errors=0,
        resource_errors=0,
    )


def test_errors_port_output_errors_and_carrier_transitions() -> None:
    (iface,) = load(ERRORS).interfaces
    assert iface.output_errors is not None
    assert iface.output_errors.carrier_transitions == 23
    assert iface.output_errors.drops == 418
    assert iface.output_errors.errors == 0
    assert iface.output_errors.collisions == 0


def test_errors_port_crc_errors_from_mac_statistics() -> None:
    (iface,) = load(ERRORS).interfaces
    assert (iface.crc_errors_in, iface.crc_errors_out) == (1187, 0)


def test_errors_port_flapped_recently_and_stats_were_cleared() -> None:
    (iface,) = load(ERRORS).interfaces
    assert iface.last_flapped == "2026-12-20 13:48:02 UTC (00:37:45 ago)"
    assert iface.last_flapped_seconds == 37 * 60 + 45
    assert iface.statistics_last_cleared == ("2026-12-01 09:00:00 UTC (2w5d 05:25 ago)")


def test_logical_unit_description_is_not_taken_for_the_physical_one() -> None:
    (iface,) = load(ERRORS).interfaces
    assert "unit 0" not in (iface.description or "")
    assert load(RANGE).interfaces[1].description is None


# --- ae bundle sample -----------------------------------------------------


def test_bundle() -> None:
    (iface,) = load(BUNDLE).interfaces
    assert (iface.name, iface.admin, iface.link) == ("ae0", "up", "up")
    assert iface.description == "CORE bundle to mx-core2-lab ae0"
    assert iface.speed == "2Gbps"
    assert iface.last_flapped_seconds == (6 * 7 + 3) * DAY + 4 * 3600 + 12 * 60


def test_bundle_has_fewer_counters_and_no_mac_statistics() -> None:
    (iface,) = load(BUNDLE).interfaces
    assert iface.input_errors == InputErrors(
        errors=0,
        drops=0,
        framing_errors=0,
        runts=0,
        giants=0,
        policed_discards=0,
        resource_errors=0,
    )
    assert iface.output_errors == OutputErrors(
        carrier_transitions=4, errors=0, drops=0, mtu_errors=0, resource_errors=0
    )
    assert iface.crc_errors_in is None
    assert iface.crc_errors_out is None


# --- two interfaces in one file -------------------------------------------


def test_range_has_two_interfaces() -> None:
    assert [(i.name, i.admin, i.link) for i in load(RANGE).interfaces] == [
        ("ge-0/0/3", "up", "down"),
        ("ge-0/0/4", "down", "down"),
    ]


def test_range_first_port_is_link_down_after_flapping() -> None:
    iface = load(RANGE).interfaces[0]
    assert iface.description == "CUSTOMER-A site 1 handoff"
    assert iface.speed == "1000mbps"
    assert iface.last_flapped_seconds == 14 * 60 + 52
    assert iface.input_errors is not None
    assert iface.input_errors.l3_incompletes == 2
    assert iface.input_errors.giants == 0
    assert iface.output_errors is not None
    assert iface.output_errors.carrier_transitions == 9


def test_range_second_port_is_admin_down_and_never_flapped() -> None:
    iface = load(RANGE).interfaces[1]
    assert iface.last_flapped == "Never"
    assert iface.last_flapped_seconds is None
    assert iface.statistics_last_cleared == "Never"
    assert iface.output_errors is not None
    assert iface.output_errors.carrier_transitions == 0


def test_one_interfaces_counters_do_not_leak_into_the_next() -> None:
    first, second = load(RANGE).interfaces
    assert first.input_errors != second.input_errors
    assert second.input_errors is not None
    assert second.input_errors.l3_incompletes == 0


def test_several_files_joined_give_all_their_interfaces() -> None:
    text = "".join(path.read_text(encoding="utf-8") for path in SAMPLES)
    assert [i.name for i in parse_interfaces_errors(text).interfaces] == [
        "et-0/2/0",
        "xe-0/1/2",
        "ae0",
        "ge-0/0/3",
        "ge-0/0/4",
    ]


# --- missing and odd fields -----------------------------------------------


def test_header_line_alone_leaves_everything_else_empty() -> None:
    report = parse_interfaces_errors(
        "Physical interface: ge-0/0/0, Enabled, Physical link is Up\n"
    )
    assert report.interfaces == (
        InterfaceErrors(name="ge-0/0/0", admin="up", link="up"),
    )


def test_header_with_only_a_name() -> None:
    report = parse_interfaces_errors("Physical interface: lo0\n")
    assert report.interfaces == (InterfaceErrors(name="lo0"),)


def test_odd_values_are_left_empty() -> None:
    (iface,) = parse_interfaces_errors(
        "Physical interface: ge-0/0/0, Enabled, Physical link is Sideways\n"
        "  Description:\n"
        "  Last flapped   : 2026-12-20 14:10:55 UTC (a while ago)\n"
        "  Input errors:\n"
        "    Errors: lots, Drops: 4, Made-up counter: 9\n"
        "  Output errors:\n"
        "  Active alarms  : None\n"
        "    CRC/Align errors                          many\n"
    ).interfaces
    assert iface.link is None
    assert iface.description is None
    assert iface.last_flapped == "2026-12-20 14:10:55 UTC (a while ago)"
    assert iface.last_flapped_seconds is None
    assert iface.input_errors == InputErrors(drops=4)
    assert iface.output_errors == OutputErrors()
    assert iface.crc_errors_in is None


def test_counters_wrapped_over_two_lines_are_all_read() -> None:
    (iface,) = parse_interfaces_errors(
        "Physical interface: ge-0/0/0, Enabled, Physical link is Up\n"
        "  Input errors:\n"
        "    Errors: 1, Drops: 2, Framing errors: 3,\n"
        "    Runts: 4, FIFO errors: 5\n"
        "  Output errors:\n"
        "    Carrier transitions: 6\n"
    ).interfaces
    assert iface.input_errors == InputErrors(
        errors=1, drops=2, framing_errors=3, runts=4, fifo_errors=5
    )
    assert iface.output_errors == OutputErrors(carrier_transitions=6)


def test_windows_line_endings_are_accepted() -> None:
    text = RANGE.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_interfaces_errors(text) == load(RANGE)


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            report = parse_interfaces_errors("\n".join(lines[:end]))
        except ParseError:
            assert end < 2  # Only before the first Physical interface line.
        else:
            assert report.interfaces


@pytest.mark.parametrize("path", SAMPLES)
def test_dropping_any_single_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    headers = sum(line.startswith("Physical interface:") for line in lines)
    for skip in range(len(lines)):
        text = "\n".join(lines[:skip] + lines[skip + 1 :])
        try:
            parse_interfaces_errors(text)
        except ParseError:
            assert lines[skip].startswith("Physical interface:")
            assert headers == 1


# --- last flapped and the non-zero filter ---------------------------------


def test_missing_last_flapped_line_is_empty_not_never() -> None:
    (iface,) = parse_interfaces_errors(
        "Physical interface: ge-0/0/0, Enabled, Physical link is Up\n"
    ).interfaces
    assert iface.last_flapped is None


@pytest.mark.parametrize(
    ("iface", "expected"),
    [
        (InterfaceErrors(name="x"), False),
        (InterfaceErrors(name="x", input_errors=InputErrors()), False),
        (
            InterfaceErrors(
                name="x",
                input_errors=InputErrors(errors=0, drops=0),
                output_errors=OutputErrors(carrier_transitions=0),
                crc_errors_in=0,
                crc_errors_out=0,
            ),
            False,
        ),
        (InterfaceErrors(name="x", input_errors=InputErrors(runts=1)), True),
        (
            InterfaceErrors(
                name="x", output_errors=OutputErrors(carrier_transitions=1)
            ),
            True,
        ),
        (InterfaceErrors(name="x", crc_errors_in=5), True),
        (InterfaceErrors(name="x", crc_errors_out=5), True),
    ],
)
def test_has_nonzero_counter(iface: InterfaceErrors, expected: bool) -> None:
    assert iface.has_nonzero_counter is expected


def test_only_nonzero_hides_the_port_with_every_counter_at_zero() -> None:
    report = load(RANGE)
    filtered = only_nonzero(report)
    assert [i.name for i in filtered.interfaces] == ["ge-0/0/3"]
    assert filtered.nonzero_only
    assert not report.nonzero_only
    assert len(report.interfaces) == 2


@pytest.mark.parametrize(
    ("path", "kept"),
    [(CLEAN, ["et-0/2/0"]), (ERRORS, ["xe-0/1/2"]), (BUNDLE, ["ae0"])],
)
def test_only_nonzero_keeps_ports_with_any_counter(path: Path, kept: list[str]) -> None:
    assert [i.name for i in only_nonzero(load(path)).interfaces] == kept


# --- errors ---------------------------------------------------------------


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match="not 'show interfaces extensive' output"):
        load(RANDOM)


@pytest.mark.parametrize(
    "path", ["interfaces_terse_mx.txt", "bgp_neighbor_healthy.txt"]
)
def test_other_command_output_is_rejected(path: str) -> None:
    with pytest.raises(ParseError, match="not 'show interfaces extensive' output"):
        parse_interfaces_errors((DATA / path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", ["", "\n\n", "  Physical interface: ge-0/0/0\n"])
def test_text_without_an_interface_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match="not 'show interfaces extensive' output"):
        parse_interfaces_errors(text)


# --- registration and CLI -------------------------------------------------


def test_registered_as_interfaces_errors() -> None:
    discover_parsers()
    info = registry.get("interfaces-errors")
    assert info.command == "show interfaces extensive"
    assert info.func is parse_interfaces_errors
    assert info.render is not None
    assert list(info.filters) == ["nonzero"]


def test_old_name_is_gone() -> None:
    discover_parsers()
    assert "interfaces-extensive" not in registry


def test_cli_text_for_errors_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-errors", str(ERRORS)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "xe-0/1/2  admin up, link up",
        "  Description:    PROVIDER-X circuit LAB-10G-0042 to mx-core2-lab",
        "  Speed:          10Gbps",
        "  Last flapped:   2026-12-20 13:48:02 UTC (00:37:45 ago) = 2265s",
        "  Stats cleared:  2026-12-01 09:00:00 UTC (2w5d 05:25 ago)",
        "  Input errors:   Errors 1204, Framing errors 1204, Runts 3, "
        "Policed discards 12",
        "  Output errors:  Carrier transitions 23, Drops 418",
        "  CRC errors:     Receive 1187",
    ]


def test_cli_text_for_clean_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-errors", str(CLEAN)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "et-0/2/0  admin up, link up"
    assert lines[-3:] == [
        "  Input errors:   all zero",
        "  Output errors:  Carrier transitions 1",
        "  CRC errors:     all zero",
    ]


def test_cli_text_for_bundle_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-errors", str(BUNDLE)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "ae0  admin up, link up"
    assert lines[-1] == "  CRC errors:     -"


def test_cli_text_for_range_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-errors", str(RANGE)]) == 0
    first, second = capsys.readouterr().out.split("\n\n")
    assert first.splitlines()[0] == "ge-0/0/3  admin up, link down"
    assert "  Input errors:   L3 incompletes 2" in first.splitlines()
    assert second.splitlines()[:2] == [
        "ge-0/0/4  admin down, link down",
        "  Description:    -",
    ]
    assert "  Last flapped:   Never" in second.splitlines()


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["parse", "interfaces-errors", str(path), "--format", "json"]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["parse", "interfaces-errors", str(BUNDLE), "--format", "json"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "interfaces": [
            {
                "name": "ae0",
                "admin": "up",
                "link": "up",
                "description": "CORE bundle to mx-core2-lab ae0",
                "speed": "2Gbps",
                "last_flapped": "2026-11-05 10:20:44 UTC (6w3d 04:12 ago)",
                "last_flapped_seconds": 3903120,
                "statistics_last_cleared": "Never",
                "input_errors": {
                    "errors": 0,
                    "drops": 0,
                    "framing_errors": 0,
                    "runts": 0,
                    "giants": 0,
                    "policed_discards": 0,
                    "l3_incompletes": None,
                    "l2_channel_errors": None,
                    "l2_mismatch_timeouts": None,
                    "fifo_errors": None,
                    "resource_errors": 0,
                },
                "output_errors": {
                    "carrier_transitions": 4,
                    "errors": 0,
                    "drops": 0,
                    "collisions": None,
                    "aged_packets": None,
                    "fifo_errors": None,
                    "hs_link_crc_errors": None,
                    "mtu_errors": 0,
                    "resource_errors": 0,
                },
                "crc_errors_in": None,
                "crc_errors_out": None,
            }
        ],
        "nonzero_only": False,
    }


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(RANGE.read_text(encoding="utf-8")))
    assert main(["parse", "interfaces-errors", "-"]) == 0
    assert capsys.readouterr().out.startswith("ge-0/0/3  admin up, link down\n")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["parse", "interfaces-errors", str(RANDOM), "--format", fmt]
    assert main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: not 'show interfaces extensive' output: "
        "no 'Physical interface: <name>' line found\n"
    )


def zero_port_file(tmp_path: Path) -> Path:
    """Write just the ge-0/0/4 block of the range sample: every counter zero."""
    text = RANGE.read_text(encoding="utf-8")
    path = tmp_path / "zero.txt"
    path.write_text(text[text.index("Physical interface: ge-0/0/4") :])
    return path


@pytest.mark.parametrize("order", ["after", "before"])
def test_cli_nonzero_flag_hides_the_all_zero_port(
    order: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tail = [str(RANGE), "--nonzero"] if order == "after" else ["--nonzero", str(RANGE)]
    assert main(["parse", "interfaces-errors", *tail]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "ge-0/0/3  admin up, link down",
        "  Description:    CUSTOMER-A site 1 handoff",
        "  Speed:          1000mbps",
        "  Last flapped:   2026-12-20 14:10:55 UTC (00:14:52 ago) = 892s",
        "  Stats cleared:  Never",
        "  Input errors:   L3 incompletes 2",
        "  Output errors:  Carrier transitions 9",
        "  CRC errors:     all zero",
    ]


def test_cli_nonzero_flag_when_every_port_is_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = zero_port_file(tmp_path)
    assert main(["parse", "interfaces-errors", str(path), "--nonzero"]) == 0
    assert capsys.readouterr().out == "No ports with non-zero counters.\n"


def test_cli_without_the_flag_still_shows_the_all_zero_port(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = zero_port_file(tmp_path)
    assert main(["parse", "interfaces-errors", str(path)]) == 0
    assert capsys.readouterr().out.startswith("ge-0/0/4  admin down, link down\n")


def test_cli_json_with_nonzero_flag(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["parse", "interfaces-errors", str(RANGE), "--format", "json", "--nonzero"]
    assert main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["nonzero_only"] is True
    assert [i["name"] for i in data["interfaces"]] == ["ge-0/0/3"]


def test_cli_json_keeps_never_as_the_last_flapped_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "interfaces-errors", str(RANGE), "--format", "json"]) == 0
    port = json.loads(capsys.readouterr().out)["interfaces"][1]
    assert port["last_flapped"] == "Never"
    assert port["last_flapped_seconds"] is None


def test_cli_old_name_is_an_unknown_parser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "interfaces-extensive", str(RANGE)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("noctk: error: no parser named 'interfaces-extensive'")
    assert "interfaces-errors" in err


def test_cli_parse_help_describes_the_nonzero_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "--nonzero interfaces-errors: hide ports where every counter is zero" in out
