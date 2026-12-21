import dataclasses
import json
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.interfaces_terse import (
    Address,
    Family,
    InterfacesTerse,
    LogicalUnit,
    PhysicalInterface,
    only_down,
    parse_interfaces_terse,
)
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
MX = DATA / "interfaces_terse_mx.txt"
ALL_UP = DATA / "interfaces_terse_all_up.txt"
MATCH = DATA / "interfaces_terse_match.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [MX, ALL_UP, MATCH]

HEADER = "Interface               Admin Link Proto    Local                 Remote\n"


def load(path: Path) -> InterfacesTerse:
    return parse_interfaces_terse(path.read_text(encoding="utf-8"))


def by_name(report: InterfacesTerse) -> dict[str, PhysicalInterface]:
    return {iface.name: iface for iface in report.interfaces}


def unit(report: InterfacesTerse, name: str) -> LogicalUnit:
    parent = by_name(report)[name.rpartition(".")[0]]
    return next(u for u in parent.units if u.name == name)


def down_names(report: InterfacesTerse) -> list[str]:
    """Names of everything the --down view would list, in order."""
    names = []
    for iface in only_down(report).interfaces:
        if iface.is_down:
            names.append(iface.name)
        names.extend(u.name for u in iface.units)
    return names


# --- MX sample ------------------------------------------------------------


def test_mx_physical_interfaces_in_order() -> None:
    assert [iface.name for iface in load(MX).interfaces] == [
        "lc-0/0/0",
        "pfe-0/0/0",
        "pfh-0/0/0",
        "ge-0/0/0",
        "ge-0/0/1",
        "ge-0/0/2",
        "ge-0/0/3",
        "ge-0/0/4",
        "ge-0/0/5",
        "xe-0/1/0",
        "xe-0/1/1",
        "xe-0/1/2",
        "xe-0/1/3",
        "et-0/2/0",
        "et-0/2/1",
        "ae0",
        "ae1",
        "ae2",
        "dsc",
        "em0",
        "fxp0",
        "irb",
        "lo0",
        "lsi",
    ]


def test_mx_unit_with_inet_and_inet6() -> None:
    assert by_name(load(MX))["ge-0/0/0"] == PhysicalInterface(
        name="ge-0/0/0",
        admin="up",
        link="up",
        units=(
            LogicalUnit(
                name="ge-0/0/0.0",
                admin="up",
                link="up",
                families=(
                    Family("inet", (Address("192.0.2.1/30"),)),
                    Family(
                        "inet6",
                        (
                            Address("2001:db8:0:1::1/64"),
                            Address("fe80::5e00:ff:fe00:100/64"),
                        ),
                    ),
                    Family("multiservice"),
                ),
            ),
        ),
    )


def test_mx_unit_with_several_addresses_on_their_own_lines() -> None:
    families = unit(load(MX), "xe-0/1/0.0").families
    assert [f.name for f in families] == ["inet", "inet6", "multiservice"]
    assert [a.local for a in families[0].addresses] == [
        "198.51.100.129/28",
        "198.51.100.145/28",
        "198.51.100.161/28",
    ]
    assert [a.local for a in families[1].addresses] == [
        "2001:db8:0:5::1/64",
        "2001:db8:0:6::1/64",
        "fe80::5e00:ff:fe00:110/64",
    ]


def test_mx_bundle_members_point_at_their_ae() -> None:
    report = load(MX)
    members = {
        name: unit(report, name).families
        for name in ("ge-0/0/1.0", "ge-0/0/2.0", "xe-0/1/1.0", "xe-0/1/2.0")
    }
    assert members == {
        "ge-0/0/1.0": (Family("aenet", (Address(None, "ae0.0"),)),),
        "ge-0/0/2.0": (Family("aenet", (Address(None, "ae0.0"),)),),
        "xe-0/1/1.0": (Family("aenet", (Address(None, "ae1.0"),)),),
        "xe-0/1/2.0": (Family("aenet", (Address(None, "ae1.0"),)),),
    }


def test_mx_ae_bundle_unit() -> None:
    families = unit(load(MX), "ae0.0").families
    assert [f.name for f in families] == [
        "inet",
        "iso",
        "inet6",
        "mpls",
        "multiservice",
    ]
    assert families[0].addresses == (Address("192.0.2.17/30"),)
    assert families[1].addresses == ()


def test_mx_loopback_units() -> None:
    lo0 = by_name(load(MX))["lo0"]
    assert [u.name for u in lo0.units] == ["lo0.0", "lo0.16384", "lo0.16385"]
    assert lo0.units[0].families == (
        Family("inet", (Address("192.0.2.254", "0/0"),)),
        Family("iso", (Address("49.0001.1920.0000.2254"),)),
        Family("inet6", (Address("2001:db8::254"), Address("fe80::5e00:ff0f:fc00:0"))),
    )
    assert lo0.units[2].families == (Family("inet"),)


def test_mx_internal_interfaces() -> None:
    interfaces = by_name(load(MX))
    assert interfaces["em0"].units[0].families == (Family("tnp", (Address("0x4"),)),)
    assert interfaces["fxp0"].units[0].families == (
        Family("inet", (Address("203.0.113.130/25"),)),
    )
    assert interfaces["dsc"].units == ()
    assert [f.name for f in interfaces["pfe-0/0/0"].units[0].families] == [
        "inet",
        "inet6",
    ]


def test_mx_port_that_is_admin_up_but_link_down() -> None:
    port = by_name(load(MX))["ge-0/0/3"]
    assert (port.admin, port.link, port.is_down) == ("up", "down", True)
    assert [u.name for u in port.down_units] == ["ge-0/0/3.0"]


def test_mx_port_that_is_admin_down_is_not_counted_as_down() -> None:
    port = by_name(load(MX))["ge-0/0/4"]
    assert (port.admin, port.link, port.is_down) == ("down", "down", False)
    # Junos shows the unit as up/down, but it is down only because the
    # port is disabled.
    assert [(u.name, u.admin, u.link) for u in port.units] == [
        ("ge-0/0/4.0", "up", "down")
    ]
    assert port.down_units == ()


def test_mx_only_down_lists_exactly_the_faulty_ones() -> None:
    assert down_names(load(MX)) == [
        "ge-0/0/3",
        "ge-0/0/3.0",
        "ge-0/0/5",
        "xe-0/1/2",
        "xe-0/1/2.0",
        "et-0/2/1",
        "ae2",
    ]


def test_only_down_marks_the_report_and_leaves_the_original_alone() -> None:
    report = load(MX)
    filtered = only_down(report)
    assert filtered.down_only
    assert not report.down_only
    assert len(report.interfaces) == 24
    assert len(filtered.interfaces) == 5


# --- all-up sample --------------------------------------------------------


def test_all_up_sample() -> None:
    report = load(ALL_UP)
    assert [(i.name, i.admin, i.link) for i in report.interfaces] == [
        ("xe-0/0/0", "up", "up"),
        ("xe-0/0/1", "up", "up"),
        ("et-0/1/0", "up", "up"),
        ("ae0", "up", "up"),
        ("fxp0", "up", "up"),
        ("lo0", "up", "up"),
    ]
    assert unit(report, "lo0.0").families == (
        Family("inet", (Address("192.0.2.253", "0/0"),)),
        Family("inet6", (Address("2001:db8::253"),)),
    )


def test_all_up_sample_has_nothing_down() -> None:
    assert only_down(load(ALL_UP)) == InterfacesTerse(interfaces=(), down_only=True)


# --- "| match" sample: no column header -----------------------------------


def test_match_sample_parses_without_the_header() -> None:
    report = load(MATCH)
    assert [(i.name, i.admin, i.link) for i in report.interfaces] == [
        ("xe-0/1/0", "up", "up"),
        ("xe-0/1/1", "up", "up"),
        ("xe-0/1/2", "up", "down"),
        ("xe-0/1/3", "down", "down"),
        ("et-0/2/0", "up", "up"),
        ("et-0/2/1", "up", "down"),
    ]
    assert down_names(report) == ["xe-0/1/2", "xe-0/1/2.0", "et-0/2/1"]


# --- format details -------------------------------------------------------


def test_unit_down_under_a_parent_that_is_up() -> None:
    report = parse_interfaces_terse(
        HEADER
        + "ae1                     up    up\n"
        + "ae1.100                 up    up   inet     192.0.2.33/30\n"
        + "ae1.200                 up    down inet     192.0.2.37/30\n"
    )
    assert down_names(report) == ["ae1.200"]
    (kept,) = only_down(report).interfaces
    assert (kept.name, kept.admin, kept.link) == ("ae1", "up", "up")


def test_unit_that_is_admin_down_is_not_counted_as_down() -> None:
    report = parse_interfaces_terse(
        "ge-0/0/0                up    up\n"
        "ge-0/0/0.5              down  down inet     192.0.2.41/30\n"
    )
    assert down_names(report) == []


def test_units_without_their_physical_line() -> None:
    report = parse_interfaces_terse(
        "ge-0/0/0.0              up    up   inet     192.0.2.1/30\n"
        "ge-0/0/3.0              up    down inet     192.0.2.13/30\n"
    )
    assert [(i.name, i.admin, i.link) for i in report.interfaces] == [
        ("ge-0/0/0", None, None),
        ("ge-0/0/3", None, None),
    ]
    assert down_names(report) == ["ge-0/0/3.0"]


def test_point_to_point_local_and_remote() -> None:
    report = parse_interfaces_terse(
        "so-0/0/0                up    up\n"
        "so-0/0/0.0              up    up   inet     192.0.2.1"
        "             --> 192.0.2.2\n"
    )
    assert unit(report, "so-0/0/0.0").families == (
        Family("inet", (Address("192.0.2.1", "192.0.2.2"),)),
    )


def test_text_before_the_table_and_more_prompts_are_ignored() -> None:
    text = "Last login: today\nsome banner\n" + MX.read_text(encoding="utf-8").replace(
        "ae0  ", "---(more)---\nae0  ", 1
    )
    assert parse_interfaces_terse(text) == load(MX)


def test_windows_line_endings_are_accepted() -> None:
    text = MX.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_interfaces_terse(text) == load(MX)


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            parse_interfaces_terse("\n".join(lines[:end]))
        except ParseError as exc:
            assert "not 'show interfaces terse' output" in str(exc)
            assert end < 2  # Only before the header or first interface.


# --- errors ---------------------------------------------------------------


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match="not 'show interfaces terse' output"):
        load(RANDOM)


@pytest.mark.parametrize(
    "path", ["bgp_summary_healthy.txt", "bgp_neighbor_flapping.txt"]
)
def test_other_command_output_is_rejected(path: str) -> None:
    with pytest.raises(ParseError, match="not 'show interfaces terse' output"):
        parse_interfaces_terse((DATA / path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", ["", "\n\n", "ge-0/0/0 is up\n", "up up\n"])
def test_text_without_interfaces_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match="not 'show interfaces terse' output"):
        parse_interfaces_terse(text)


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ("ge-0/0/0  up  up\nthis is not an interface\n", "line 3: cannot read"),
        ("ge-0/0/0  up  sideways\n", "line 2: cannot read"),
        ("ge-0/0/0  up  up  inet  192.0.2.1/30\n", "line 2: cannot read"),
        (
            "ge-0/0/0.0  up  up  inet  192.0.2.1/30  192.0.2.5/30\n",
            "line 2: cannot read",
        ),
        ("ge-0/0/0.0  up  up  inet  --> a b\n", "line 2: cannot read"),
        (
            "ge-0/0/0.0  up  up  192.0.2.1/30\n",
            "line 2: address without a protocol family",
        ),
        (
            "ge-0/0/0.0  up  up\n        192.0.2.1/30\n",
            "line 3: address without a protocol family",
        ),
        (
            "ge-0/0/0  up  up\n      inet  192.0.2.1/30\n",
            "line 3: address line without a logical unit above it",
        ),
    ],
)
def test_bad_lines_name_the_line(lines: str, expected: str) -> None:
    with pytest.raises(ParseError, match=expected):
        parse_interfaces_terse(HEADER + lines)


# --- registration and CLI -------------------------------------------------


def test_registered_as_interfaces_terse_with_a_down_filter() -> None:
    discover_parsers()
    info = registry.get("interfaces-terse")
    assert info.command == "show interfaces terse"
    assert info.func is parse_interfaces_terse
    assert info.render is not None
    assert list(info.filters) == ["down"]


def test_cli_lists_interfaces_terse(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parsers"]) == 0
    rows = [line.split(maxsplit=1) for line in capsys.readouterr().out.splitlines()]
    assert ["interfaces-terse", "show interfaces terse"] in rows


def test_cli_text_for_all_up_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-terse", str(ALL_UP)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Physical interfaces: 6  up: 6  link down: 0  admin down: 0",
        "",
        "INTERFACE   ADMIN  LINK  FAMILY  ADDRESS",
        "xe-0/0/0    up     up",
        "xe-0/0/0.0  up     up    aenet   --> ae0.0",
        "xe-0/0/1    up     up",
        "xe-0/0/1.0  up     up    aenet   --> ae0.0",
        "et-0/1/0    up     up",
        "et-0/1/0.0  up     up    inet    203.0.113.1/31",
        "                         inet6   2001:db8:0:20::1/127",
        "                                 fe80::5e00:ff:fe00:220/64",
        "ae0         up     up",
        "ae0.0       up     up    inet    192.0.2.18/30",
        "                         inet6   2001:db8:0:10::2/64",
        "                                 fe80::5e00:ff:fe00:2f0/64",
        "fxp0        up     up",
        "fxp0.0      up     up    inet    203.0.113.131/25",
        "lo0         up     up",
        "lo0.0       up     up    inet    192.0.2.253 --> 0/0",
        "                         inet6   2001:db8::253",
    ]


def test_cli_text_for_mx_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-terse", str(MX)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Physical interfaces: 24  up: 17  link down: 5  admin down: 2"
    assert "ge-0/0/3         up     down" in lines
    assert "ge-0/0/4         down   down" in lines
    at = lines.index("xe-0/1/0.0       up     up    inet          198.51.100.129/28")
    assert lines[at + 1 : at + 4] == [
        "                                            198.51.100.145/28",
        "                                            198.51.100.161/28",
        "                              inet6         2001:db8:0:5::1/64",
    ]
    names = [line.split()[0] for line in lines[3:] if not line.startswith(" ")]
    report = load(MX)
    assert names == [
        name for i in report.interfaces for name in (i.name, *(u.name for u in i.units))
    ]


@pytest.mark.parametrize("order", ["after", "before"])
def test_cli_down_flag_for_mx_sample(
    order: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tail = [str(MX), "--down"] if order == "after" else ["--down", str(MX)]
    assert main(["parse", "interfaces-terse", *tail]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Admin up with link down: 5 physical, 2 logical",
        "",
        "INTERFACE   ADMIN  LINK  FAMILY        ADDRESS",
        "ge-0/0/3    up     down",
        "ge-0/0/3.0  up     down  inet          192.0.2.13/30",
        "                         multiservice",
        "ge-0/0/5    up     down",
        "xe-0/1/2    up     down",
        "xe-0/1/2.0  up     down  aenet         --> ae1.0",
        "et-0/2/1    up     down",
        "ae2         up     down",
    ]


def test_cli_down_flag_for_match_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-terse", str(MATCH), "--down"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Admin up with link down: 2 physical, 1 logical",
        "",
        "INTERFACE   ADMIN  LINK  FAMILY  ADDRESS",
        "xe-0/1/2    up     down",
        "xe-0/1/2.0  up     down  aenet   --> ae1.0",
        "et-0/2/1    up     down",
    ]


def test_cli_down_flag_when_nothing_is_down(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "interfaces-terse", str(ALL_UP), "--down"]) == 0
    assert capsys.readouterr().out == "Nothing is admin up with link down.\n"


def test_cli_down_flag_hides_an_up_parent_but_shows_its_down_unit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "terse.txt"
    path.write_text(
        HEADER
        + "ae1                     up    up\n"
        + "ae1.100                 up    up   inet     192.0.2.33/30\n"
        + "ae1.200                 up    down inet     192.0.2.37/30\n"
    )
    assert main(["parse", "interfaces-terse", str(path), "--down"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Admin up with link down: 0 physical, 1 logical",
        "",
        "INTERFACE  ADMIN  LINK  FAMILY  ADDRESS",
        "ae1.200    up     down  inet    192.0.2.37/30",
    ]


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "interfaces-terse", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "interfaces-terse", str(ALL_UP), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"interfaces", "down_only"}
    assert data["down_only"] is False
    assert data["interfaces"][-1] == {
        "name": "lo0",
        "admin": "up",
        "link": "up",
        "units": [
            {
                "name": "lo0.0",
                "admin": "up",
                "link": "up",
                "families": [
                    {
                        "name": "inet",
                        "addresses": [{"local": "192.0.2.253", "remote": "0/0"}],
                    },
                    {
                        "name": "inet6",
                        "addresses": [{"local": "2001:db8::253", "remote": None}],
                    },
                ],
            }
        ],
    }


def test_cli_json_with_down_flag(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["parse", "interfaces-terse", str(MX), "--format", "json", "--down"]
    assert main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["down_only"] is True
    assert [
        (i["name"], [u["name"] for u in i["units"]]) for i in data["interfaces"]
    ] == [
        ("ge-0/0/3", ["ge-0/0/3.0"]),
        ("ge-0/0/5", []),
        ("xe-0/1/2", ["xe-0/1/2.0"]),
        ("et-0/2/1", []),
        ("ae2", []),
    ]


@pytest.mark.parametrize("extra", [[], ["--down"], ["--format", "json"]])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    extra: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "interfaces-terse", str(RANDOM), *extra]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: not 'show interfaces terse' output: "
        "no 'Interface  Admin  Link' header or interface lines found\n"
    )


def test_cli_damaged_line_names_file_and_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad.txt"
    path.write_text(HEADER + "ge-0/0/0  up  up\ngarbage here\n")
    assert main(["parse", "interfaces-terse", str(path)]) == 1
    assert capsys.readouterr().err == (
        f"noctk: error: {path}: line 3: cannot read 'garbage here'\n"
    )


def test_cli_down_flag_on_a_parser_without_it_is_a_clear_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = DATA / "bgp_summary_stuck.txt"
    assert main(["parse", "bgp-summary", str(path), "--down"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "noctk: error: the bgp-summary parser has no --down option\n"


def test_cli_parse_help_describes_the_down_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["parse", "--help"])
    assert exc.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "--down interfaces-terse: show only what is admin up with link down" in out
