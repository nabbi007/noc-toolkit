import dataclasses
import io
import json
from pathlib import Path

import pytest

from noctk.cli import main
from noctk.parsers.bgp_neighbor import (
    BgpNeighbor,
    BgpNeighborReport,
    ErrorCount,
    NeighborTable,
    parse_bgp_neighbor,
)
from noctk.parsers.bgp_summary import parse_bgp_summary
from noctk.registry import ParseError, discover_parsers, registry

DATA = Path(__file__).parent / "data"
HEALTHY = DATA / "bgp_neighbor_healthy.txt"
STUCK = DATA / "bgp_neighbor_stuck.txt"
FLAPPING = DATA / "bgp_neighbor_flapping.txt"
RANDOM = DATA / "random_text.txt"
SAMPLES = [HEALTHY, STUCK, FLAPPING]

COMPLETE = "RIB State: BGP restart is complete"


def load(path: Path) -> BgpNeighborReport:
    return parse_bgp_neighbor(path.read_text(encoding="utf-8"))


# --- healthy sample -------------------------------------------------------


def test_healthy_has_two_neighbors_one_after_the_other() -> None:
    assert [n.address for n in load(HEALTHY).neighbors] == [
        "192.0.2.1",
        "2001:db8:ffff::2",
    ]


def test_healthy_external_ipv4_neighbor() -> None:
    assert load(HEALTHY).neighbors[0] == BgpNeighbor(
        address="192.0.2.1",
        port=179,
        peer_as=64512,
        local_address="192.0.2.2",
        local_as=64600,
        description="TRANSIT-A primary",
        group="EBGP-TRANSIT",
        routing_instance="master",
        peer_type="External",
        state="Established",
        last_state="OpenConfirm",
        last_event="RecvKeepAlive",
        last_error=None,
        flaps=0,
        last_flap_event=None,
        errors=(),
        hold_time=90,
        active_hold_time=90,
        keepalive_interval=30,
        peer_id="192.0.2.1",
        local_id="192.0.2.254",
        tables=(
            NeighborTable(
                name="inet.0",
                rib_state="BGP restart is complete",
                send_state="in sync",
                active=612,
                received=904,
                accepted=904,
                suppressed=0,
                advertised=12,
            ),
        ),
    )


def test_healthy_internal_ipv6_neighbor_without_a_description() -> None:
    neighbor = load(HEALTHY).neighbors[1]
    assert neighbor.port == 179
    assert neighbor.local_address == "2001:db8:ffff::1"
    assert (neighbor.peer_as, neighbor.local_as) == (64600, 64600)
    assert neighbor.peer_type == "Internal"
    assert neighbor.state == "Established"
    assert neighbor.description is None
    assert neighbor.group == "IBGP-CORE"
    assert (neighbor.hold_time, neighbor.active_hold_time) == (90, 30)
    assert neighbor.keepalive_interval == 10


def test_healthy_neighbor_with_two_tables() -> None:
    tables = load(HEALTHY).neighbors[1].tables
    assert [
        (t.name, t.active, t.received, t.accepted, t.advertised) for t in tables
    ] == [
        ("inet.0", 1210, 1842, 1842, 630),
        ("inet6.0", 301, 426, 420, 88),
    ]


def test_io_thread_state_is_not_taken_as_the_session_state() -> None:
    assert all(n.state == "Established" for n in load(HEALTHY).neighbors)


# --- stuck sample ---------------------------------------------------------


def test_stuck_neighbor_in_active_after_hold_timer_expiry() -> None:
    (neighbor,) = load(STUCK).neighbors
    assert neighbor == BgpNeighbor(
        address="192.0.2.21",
        port=None,
        peer_as=64521,
        local_address="192.0.2.22",
        local_as=64600,
        description="TRANSIT-B backup link",
        group="EBGP-TRANSIT",
        routing_instance="master",
        peer_type="External",
        state="Active",
        last_state="Idle",
        last_event="Start",
        last_error="Hold Timer Expired Error",
        flaps=3,
        last_flap_event="HoldTime",
        errors=(ErrorCount("Hold Timer Expired Error", sent=3, received=0),),
        hold_time=90,
    )


def test_stuck_neighbor_has_no_session_fields_or_tables() -> None:
    (neighbor,) = load(STUCK).neighbors
    assert neighbor.tables == ()
    assert neighbor.active_hold_time is None
    assert neighbor.keepalive_interval is None
    assert neighbor.peer_id is None
    assert neighbor.local_id is None


# --- flapping sample ------------------------------------------------------


def test_flapping_neighbor_is_up_with_a_cease_and_many_flaps() -> None:
    neighbor = load(FLAPPING).neighbors[0]
    assert neighbor.address == "192.0.2.45"
    assert neighbor.peer_as == 64531
    assert neighbor.state == "Established"
    assert neighbor.last_state == "OpenConfirm"
    assert neighbor.last_error == "Cease"
    assert neighbor.flaps == 37
    assert neighbor.last_flap_event == "RecvNotify"
    assert neighbor.errors == (
        ErrorCount("Cease", sent=2, received=34),
        ErrorCount("Hold Timer Expired Error", sent=1, received=0),
    )
    assert sum(e.sent + e.received for e in neighbor.errors) == neighbor.flaps
    assert [(t.name, t.received, t.accepted) for t in neighbor.tables] == [
        ("inet.0", 15, 15)
    ]


def test_flapping_second_neighbor_is_down_with_no_local_address() -> None:
    neighbor = load(FLAPPING).neighbors[1]
    assert neighbor.address == "198.51.100.61"
    assert neighbor.peer_as == 65040
    assert neighbor.local_address is None
    assert neighbor.local_as == 64600
    assert neighbor.description is None
    assert neighbor.state == "Active"
    assert neighbor.last_error == "Cease"
    assert neighbor.flaps == 12
    assert neighbor.errors == (ErrorCount("Cease", sent=0, received=12),)
    assert neighbor.hold_time == 30
    assert neighbor.tables == ()


def test_one_neighbors_lines_do_not_leak_into_the_next() -> None:
    first, second = load(FLAPPING).neighbors
    assert first.description == "CUSTOMER-B site 2"
    assert second.description is None
    assert second.peer_id is None


# --- missing and odd fields -----------------------------------------------


def test_peer_line_alone_leaves_everything_else_empty() -> None:
    report = parse_bgp_neighbor("Peer: 192.0.2.1 AS 64512 Local: 192.0.2.2 AS 64600\n")
    assert report.neighbors == (
        BgpNeighbor(
            address="192.0.2.1",
            peer_as=64512,
            local_address="192.0.2.2",
            local_as=64600,
        ),
    )


def test_peer_line_with_only_an_address() -> None:
    (neighbor,) = parse_bgp_neighbor("Peer: 2001:db8::1+179\n").neighbors
    assert (neighbor.address, neighbor.port) == ("2001:db8::1", 179)
    assert neighbor.peer_as is None
    assert neighbor.local_as is None


def test_values_that_are_not_numbers_are_left_empty() -> None:
    (neighbor,) = parse_bgp_neighbor(
        "Peer: 192.0.2.1+bgp AS 1.10 Local: 192.0.2.2 AS sixty\n"
        "  Type: External\n"
        "  Last State: Idle\n"
        "  Description:\n"
        "  Local Address: 192.0.2.2 Holdtime: never Preference: 170\n"
        "  Number of flaps: lots\n"
        "  Table inet.0\n"
        "    Received prefixes: many\n"
    ).neighbors
    assert neighbor.port is None
    assert neighbor.peer_as is None
    assert neighbor.local_as is None
    assert neighbor.peer_type == "External"
    assert neighbor.state is None
    assert (neighbor.last_state, neighbor.last_event) == ("Idle", None)
    assert neighbor.description is None
    assert neighbor.hold_time is None
    assert neighbor.flaps is None
    assert neighbor.tables == (NeighborTable(name="inet.0"),)


def test_table_ends_at_the_next_line_of_the_neighbor() -> None:
    (neighbor,) = parse_bgp_neighbor(
        "Peer: 192.0.2.1+179 AS 64512 Local: 192.0.2.2+1024 AS 64600\n"
        "  Table inet.0 Bit: 20000\n"
        "    Received prefixes: 5\n"
        "  Last traffic (seconds): Received 1 Sent 1 Checked 1\n"
        "    Accepted prefixes: 99\n"
    ).neighbors
    assert neighbor.tables == (NeighborTable(name="inet.0", received=5),)


def test_text_before_the_first_neighbor_is_ignored() -> None:
    text = "some banner\n  State: Confused\n" + STUCK.read_text(encoding="utf-8")
    assert parse_bgp_neighbor(text) == load(STUCK)


def test_windows_line_endings_are_accepted() -> None:
    text = HEALTHY.read_text(encoding="utf-8").replace("\n", "\r\n")
    assert parse_bgp_neighbor(text) == load(HEALTHY)


def test_two_files_joined_give_all_their_neighbors() -> None:
    text = STUCK.read_text(encoding="utf-8") + FLAPPING.read_text(encoding="utf-8")
    assert [n.address for n in parse_bgp_neighbor(text).neighbors] == [
        "192.0.2.21",
        "192.0.2.45",
        "198.51.100.61",
    ]


@pytest.mark.parametrize("path", SAMPLES)
def test_output_cut_off_at_any_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for end in range(len(lines) + 1):
        try:
            report = parse_bgp_neighbor("\n".join(lines[:end]))
        except ParseError:
            assert end < 2  # Only before the first Peer: line.
        else:
            assert report.neighbors


@pytest.mark.parametrize("path", SAMPLES)
def test_dropping_any_single_line_never_crashes(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for skip in range(len(lines)):
        text = "\n".join(lines[:skip] + lines[skip + 1 :])
        try:
            report = parse_bgp_neighbor(text)
        except ParseError:
            # Only when the dropped line was the file's single Peer: line.
            assert lines[skip].startswith("Peer:")
            assert sum(line.startswith("Peer:") for line in lines) == 1
        else:
            assert report.neighbors


# --- errors ---------------------------------------------------------------


def test_random_text_file_is_rejected() -> None:
    with pytest.raises(ParseError, match="not 'show bgp neighbor' output"):
        load(RANDOM)


def test_random_text_file_is_rejected_by_bgp_summary_too() -> None:
    with pytest.raises(ParseError, match="not 'show bgp summary' output"):
        parse_bgp_summary(RANDOM.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "text",
    ["", "\n\n", "Peer ID: 192.0.2.1\n", "Peer: nobody AS 64512\n"],
)
def test_text_without_a_neighbor_is_rejected(text: str) -> None:
    with pytest.raises(ParseError, match="not 'show bgp neighbor' output"):
        parse_bgp_neighbor(text)


def test_bgp_summary_output_is_not_neighbor_output() -> None:
    text = (DATA / "bgp_summary_healthy.txt").read_text(encoding="utf-8")
    with pytest.raises(ParseError, match="not 'show bgp neighbor' output"):
        parse_bgp_neighbor(text)


def test_bgp_not_running() -> None:
    with pytest.raises(ParseError, match="BGP is not running on this device"):
        parse_bgp_neighbor("noc@lab> show bgp neighbor\nBGP is not running\n")


# --- registration and CLI -------------------------------------------------


def test_registered_as_bgp_neighbor() -> None:
    discover_parsers()
    info = registry.get("bgp-neighbor")
    assert info.command == "show bgp neighbor"
    assert info.func is parse_bgp_neighbor
    assert info.render is not None


def test_cli_lists_bgp_neighbor(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parsers"]) == 0
    rows = [line.split(maxsplit=1) for line in capsys.readouterr().out.splitlines()]
    assert ["bgp-neighbor", "show bgp neighbor"] in rows


def test_cli_text_for_stuck_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "bgp-neighbor", str(STUCK)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "Peer 192.0.2.21",
        "  Description:      TRANSIT-B backup link",
        "  Group:            EBGP-TRANSIT",
        "  Type:             External",
        "  Peer AS:          64521",
        "  Local AS:         64600",
        "  State:            Active",
        "  Last state:       Idle",
        "  Last error:       Hold Timer Expired Error",
        "  Flaps:            3",
        "  Last flap event:  HoldTime",
        "  Notifications:    Hold Timer Expired Error (sent 3, received 0)",
        "  Hold time:        90s",
    ]


def test_cli_text_for_flapping_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "bgp-neighbor", str(FLAPPING)]) == 0
    first, second = capsys.readouterr().out.split("\n\nPeer ")
    assert first.splitlines()[0] == "Peer 192.0.2.45"
    assert "  Last error:       Cease" in first.splitlines()
    assert "  Flaps:            37" in first.splitlines()
    assert (
        "  Notifications:    Cease (sent 2, received 34); "
        "Hold Timer Expired Error (sent 1, received 0)"
    ) in first.splitlines()
    assert first.splitlines()[-2:] == [
        "  TABLE   ACTIVE  RECEIVED  ACCEPTED  ADVERTISED",
        "  inet.0  2       15        15        402",
    ]
    assert second.splitlines()[0] == "198.51.100.61"
    assert "  Description:      -" in second.splitlines()
    assert "TABLE" not in second


def test_cli_text_for_healthy_sample(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "bgp-neighbor", str(HEALTHY)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines.count("  State:            Established") == 2
    assert lines.count("  Last error:       -") == 2
    assert lines[-3:] == [
        "  TABLE    ACTIVE  RECEIVED  ACCEPTED  ADVERTISED",
        "  inet.0   1210    1842      1842      630",
        "  inet6.0  301     426       420       88",
    ]


@pytest.mark.parametrize("path", SAMPLES)
def test_cli_json_matches_the_parsed_dataclasses(
    path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "bgp-neighbor", str(path), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    expected = json.loads(json.dumps(dataclasses.asdict(load(path))))
    assert json.loads(captured.out) == expected


def test_cli_json_shape_for_a_down_neighbor(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["parse", "bgp-neighbor", str(STUCK), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "neighbors": [
            {
                "address": "192.0.2.21",
                "port": None,
                "peer_as": 64521,
                "local_address": "192.0.2.22",
                "local_as": 64600,
                "description": "TRANSIT-B backup link",
                "group": "EBGP-TRANSIT",
                "routing_instance": "master",
                "peer_type": "External",
                "state": "Active",
                "last_state": "Idle",
                "last_event": "Start",
                "last_error": "Hold Timer Expired Error",
                "flaps": 3,
                "last_flap_event": "HoldTime",
                "errors": [
                    {"error": "Hold Timer Expired Error", "sent": 3, "received": 0}
                ],
                "hold_time": 90,
                "active_hold_time": None,
                "keepalive_interval": None,
                "peer_id": None,
                "local_id": None,
                "tables": [],
            }
        ]
    }


def test_cli_reads_standard_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(STUCK.read_text(encoding="utf-8")))
    assert main(["parse", "bgp-neighbor", "-"]) == 0
    assert capsys.readouterr().out.startswith("Peer 192.0.2.21\n")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_random_text_is_one_error_line_not_a_traceback(
    fmt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["parse", "bgp-neighbor", str(RANDOM), "--format", fmt]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"noctk: error: {RANDOM}: not 'show bgp neighbor' output: "
        "no 'Peer: <address> AS ...' line found\n"
    )
